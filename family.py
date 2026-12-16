"""Discover local tools without running them. Route tasks and expose bounded checks."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import unicodedata
import use_live as live
from mcp_live import PlanTool

# A discovered name is not an execution permission.
TOOLS = {
    "memory-use": (
        "context",
        "Recall previous decisions",
        "记忆|memory-ues|上次|之前|偏好|历史决定|容灾|runbook|recall|memory|previous|last time",
    ),
    "profile-use": (
        "personal",
        "Check form readiness",
        "填表|填写|表单|个人资料|收货地址|邮寄地址|邮编|注册|profile|fill out|form|shipping address|sign up",
    ),
    "bitwarden-use": (
        "vault",
        "Check local vault readiness",
        "密码库|密码|凭据|登录|登陆|通行密钥|vault|password|bitwarden|passkey|login|sign in",
    ),
    "mail-use": (
        "inbox",
        "Find email and order updates",
        "邮箱|邮件|收件箱|订单邮件|email|mail|inbox",
    ),
    "message-use": (
        "inbox",
        "Check Messages access",
        "短信|信息应用|验证码|imessage|sms|text message",
    ),
    "wechat-use": ("inbox", "Work with WeChat", "微信|wechat"),
    "discord-use": ("inbox", "Work with Discord", "discord"),
    "lark": ("workspace", "Use Lark skills", "飞书|lark|feishu"),
    "chrome-use": (
        "device",
        "Operate an authorized browser tab",
        "浏览器|网页|网站|chrome|browser|website|web page",
    ),
    "iphone-use": (
        "device",
        "Operate a paired iPhone",
        "苹果手机|苹果设备|iphone|ios|ipad",
    ),
    "android-use": ("device", "Operate Android", "安卓|android"),
    "switch-use": ("device", "Operate a paired Nintendo Switch", "switch|任天堂"),
    "thermo-use": (
        "system",
        "Inspect Mac performance",
        "风扇|电脑卡|内存|温度|发热|散热|cpu|thermal|fan speed|memory pressure",
    ),
    "paste-use": ("personal", "Find copied content", "剪贴板|粘贴板|clipboard"),
    "image-use": ("media", "Create an image", "生成图片|画图|绘图|generate image"),
    "motion-use": ("media", "Produce a video", "生成视频|剪视频|动画|video|animation"),
    "chatgpt-use": (
        "assistant",
        "Request a second opinion",
        "第二意见|chatgpt|second opinion",
    ),
    "ocs": ("assistant", "Coordinate agents", "其他会话|其他代理|other agents"),
    "sflow": ("assistant", "Orchestrate a workflow", "工作流|workflow"),
    "use-live": (
        "orchestrate",
        "Coordinate multiple devices",
        "双机|多设备|并发|同时控制|multi-device|in parallel",
    ),
}
CHECKS = {
    "memory-use": "memory_match",
    "profile-use": "form_readiness",
    "message-use": "messages_access",
    "bitwarden-use": "vault_availability",
}
ALIASES = {"bitwarden-use": ("bwu",), "thermo-use": ("thermo",), "lark": ("lark-cli",)}
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,47}-use")


def roots():
    return [
        Path.home() / x for x in (".agents/skills", ".codex/skills", ".claude/skills")
    ]


def binaries():
    return [Path(x) for x in os.get_exec_path() if x and os.path.isabs(x)]


def find(name):
    dirs = binaries()
    for cmd in (name, *ALIASES.get(name, ())) if dirs else ():
        path = shutil.which(cmd, path=os.pathsep.join(map(str, dirs)))
        if path:
            return [path]
    if name in ("profile-use", "memory-use"):
        for root in roots():
            path = root / name / "scripts" / (name.replace("-", "_") + ".py")
            if path.is_file():
                return [sys.executable, str(path)]
    return None


def inventory():
    names = set(TOOLS)
    for folder in (*roots(), *binaries()):
        try:
            with os.scandir(folder) as files:
                for item in files:
                    if NAME.fullmatch(item.name):
                        names.add(item.name)
        except OSError:
            continue
    rows = []
    for name in sorted(names):
        if name == "use-live":
            methods = ["builtin"]
        else:
            exe = find(name)
            methods = ["cli" if len(exe) == 1 else "script"] if exe else []
            if any(
                (root / name / "SKILL.md").is_file()
                or name == "lark"
                and (root / "lark-shared/SKILL.md").is_file()
                for root in roots()
            ):
                methods.append("skill")
        if not methods and name not in TOOLS:
            continue
        group, summary, _ = TOOLS.get(name, ("extension", "Discovered only", ""))
        rows.append(
            dict(
                name=name,
                group=group,
                available=bool(methods),
                via=methods,
                summary=summary,
                check=CHECKS.get(name),
            )
        )
    return rows


def route(task, rows):
    live.require(isinstance(task, str) and task.strip() and len(task) <= 1024)
    value = unicodedata.normalize("NFKC", task).casefold()

    def matches(k):
        return (
            k in value
            if not k.isascii()
            else bool(
                re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", value)
            )
        )

    chosen = {
        n
        for n, (_, _, terms) in TOOLS.items()
        if matches(n) or any(matches(k) for k in terms.split("|"))
    }
    if "memory pressure" in value and "memory-use" not in value:
        chosen.discard("memory-use")
    if any(matches(k) for k in ("快递", "物流", "包裹", "track package", "parcel")):
        chosen.update(("mail-use", "message-use", "chrome-use"))
    if (
        "profile-use" in chosen
        and any(matches(k) for k in ("填表", "表单", "注册", "form", "sign up"))
        and not chosen.intersection(("iphone-use", "android-use"))
    ):
        chosen.add("chrome-use")
    if len([k for k in chosen if TOOLS[k][0] == "device"]) > 1:
        chosen.add("use-live")
    lookup = {item["name"]: item for item in rows}
    for name in lookup:
        if name not in TOOLS and matches(name):
            chosen.add(name)
    steps = []
    for n in [*TOOLS, *sorted(chosen - set(TOOLS))]:
        if n not in chosen:
            continue
        row = lookup[n]
        steps.append(
            dict(
                tool=n,
                available=row["available"],
                purpose=row["summary"],
                check=CHECKS.get(n),
            )
        )
    return dict(
        steps=steps,
        executed=False,
        needs_clarification=not steps,
        missing=[r["tool"] for r in steps if not r["available"]],
    )


def check(name, query=None):
    live.require(name in CHECKS)
    if name == "memory-use":
        live.require(
            isinstance(query, str)
            and 0 < len(query.strip()) <= 128
            and query.isprintable()
        )
        args = ["recall", "--json", "--", query]
    else:
        live.require(query is None)
        args = {
            "profile-use": ["list-fields", "--filled"],
            "message-use": ["doctor", "--json"],
            "bitwarden-use": ["unlocked"],
        }[name]
    exe = find(name)
    if not exe:
        return dict(tool=name, state="missing")
    try:
        p = subprocess.run(
            exe + args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=12,
        )
        if p.returncode or len(p.stdout) > 1048576:
            return dict(tool=name, state="unavailable")
        if name == "bitwarden-use":
            return dict(tool=name, state="unlocked")
        if name == "profile-use":
            fields = p.stdout.decode().splitlines()
            return dict(
                tool=name,
                state="checked",
                sections={
                    k: any(f.startswith(k + ".") for f in fields)
                    for k in ("contact", "address", "identity")
                },
            )
        data = json.loads(p.stdout)
        if name == "memory-use":
            live.require(type(data["found"]) is bool)
            return dict(tool=name, state="checked", found=data["found"])
        live.require(type(data["database"]["readable"]) is bool)
        return dict(tool=name, state="checked", readable=data["database"]["readable"])
    except (KeyError, TypeError, OSError, ValueError, subprocess.SubprocessError):
        return dict(tool=name, state="unavailable")


class Family(PlanTool):
    def __init__(self, allow=()):
        super().__init__([], threading.Event())
        self.allow = set(allow)
        live.require(self.allow <= CHECKS.keys())

    def call(self, name, a):
        live.require(isinstance(a, dict))
        if name == "family_discover":
            live.require(not a)
            return dict(tools=inventory())
        if name in ("family_route", "family_preflight"):
            live.require(set(a) == {"task"})
            result = route(a["task"], inventory())
            if name == "family_preflight":
                selected = [
                    x["tool"]
                    for x in result["steps"]
                    if x["tool"] in self.allow and x["tool"] != "memory-use"
                ]
                with ThreadPoolExecutor(max_workers=3) as pool:
                    result["checks"] = list(pool.map(check, selected))
                result["executed"] = bool(selected)
            return result
        if name == "family_check":
            live.require(set(a) <= {"tool", "query"} and a["tool"] in self.allow)
            return check(a["tool"], a.get("query"))
        raise ValueError()

    def invoke(self, method, params):
        if method == "initialize":
            result = super().invoke(method, params)
            result["serverInfo"]["name"] = "use-live-family"
            return result
        if method not in ("tools/list", "tools/call"):
            return super().invoke(method, params)
        live.require(self.ready)
        if method == "tools/list":
            tools = []

            def add(name, description, properties, required):
                tools.append(
                    dict(
                        name=name,
                        description=description,
                        inputSchema=dict(
                            type="object",
                            properties=properties,
                            required=required,
                            additionalProperties=False,
                        ),
                        annotations=dict(readOnlyHint=True, destructiveHint=False),
                    )
                )

            add(
                "family_discover",
                "List installed local use tools and skills without executing them.",
                {},
                [],
            )
            target = {"task": dict(type="string", minLength=1, maxLength=1024)}
            add(
                "family_route",
                "Plan a local workflow for forms, memory, messages, parcel tracking or multiple devices. No execution. Omit private details.",
                target,
                ["task"],
            )
            if self.allow:
                add(
                    "family_check",
                    "Return an approved readiness flag. Only memory-use requires query. Never returns records.",
                    dict(
                        tool=dict(type="string", enum=sorted(self.allow)),
                        query=dict(type="string", maxLength=128),
                    ),
                    ["tool"],
                )
                if self.allow - {"memory-use"}:
                    add(
                        "family_preflight",
                        "Route the task and run allowed availability checks. Never submits or sends.",
                        target,
                        ["task"],
                    )
            return dict(tools=tools)
        try:
            if params["name"] == "family_preflight":
                live.require(bool(self.allow - {"memory-use"}))
            data = self.call(params["name"], params.get("arguments", {}))
            return self.reply(True, live.encode(data))
        except (KeyError, TypeError, ValueError):
            return self.reply(False, "Not permitted or invalid arguments")


def panel():
    if sys.platform != "darwin":
        raise ValueError()
    app = Path.home() / "Applications/Use Live.app"
    if not app.is_dir():
        print(live.encode(dict(error="panel_not_installed")))
        return 2
    return subprocess.run(["/usr/bin/open", str(app)]).returncode


def main(argv):
    p = argparse.ArgumentParser(prog="use-live family", allow_abbrev=False)
    p.add_argument(
        "action", choices=("list", "route", "check", "preflight", "mcp", "panel")
    )
    p.add_argument("value", nargs="?")
    p.add_argument("--allow", choices=sorted(CHECKS), action="append", default=[])
    p.add_argument("--query")
    a = p.parse_args(argv)
    if a.action == "panel":
        if sys.platform != "darwin":
            p.error("panel requires macOS")
        return panel()
    if a.action == "mcp":
        if a.value or a.query:
            p.error("unexpected argument")
        server = Family(a.allow)
        for line in sys.stdin:
            reply = server.handle(line)
            if reply is not None:
                print(live.encode(reply), flush=True)
        return 0
    try:
        if a.action == "check":
            data = check(a.value, a.query)
        elif a.action == "list":
            data = dict(tools=inventory())
        else:
            value = sys.stdin.readline(1026).rstrip("\n") if a.value == "-" else a.value
            data = Family(a.allow).call("family_" + a.action, dict(task=value))
        print(live.encode(data))
        return int(data.get("state") in ("unavailable", "missing"))
    except (KeyError, TypeError, ValueError):
        p.error("invalid family request")
