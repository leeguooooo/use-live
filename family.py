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
import time
from mcp_jobs import Jobs, RequestError
import unicodedata
import use_live as live
from mcp_live import PlanTool

# A discovered name is not an execution permission.
TOOLS = {
    "memory-use": (
        "context",
        "Recall previous decisions",
        "记忆|memory-ues|上次|之前|偏好|历史决定|容灾|发版|发布新版本|发个新版本|发布到github|账单锁|github actions|gh release|gh run|github release|runbook|recall|memory|previous|last time",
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


def local_hint(task, session):
    """An explicit machine opt-in, independent from private note and vault checks."""
    if os.environ.get("MEMORY_USE_RECALL_OFF"):
        return None
    state = (
        Path(
            os.environ.get(
                "MEMORY_USE_STATE_DIR", Path.home() / ".local/state/memory-use"
            )
        )
        / "recall"
    )
    try:
        if not (state / "allow-family").is_file():
            return None
        import socket
        import stat

        info = state.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            return None
        path = state / "hint.sock"
        st = path.lstat()
        if (
            not stat.S_ISSOCK(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_mode & 0o077
        ):
            return None
        deadline = time.monotonic() + 0.009
        payload = live.encode(
            dict(
                hook_event_name="hint", prompt=task, session_id=session, cwd=os.getcwd()
            )
        ).encode()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(0.003)
            conn.connect(str(path))
            conn.sendall(payload)
            conn.shutdown(socket.SHUT_WR)
            raw = bytearray()
            while len(raw) < 2048:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                conn.settimeout(remaining)
                block = conn.recv(2048)
                if not block:
                    break
                raw.extend(block)
        if not raw or len(raw) >= 2048:
            return None
        obj = json.loads(raw)
        hint = obj.get("hint") if isinstance(obj, dict) else None
        if (
            isinstance(hint, str)
            and hint.isprintable()
            and 0 < len(hint.encode()) <= 200
        ):
            return hint
    except (AttributeError, OSError, TypeError, ValueError, RecursionError):
        pass
    return None


class Family(PlanTool):
    def __init__(self, allow=(), jobs=None):
        super().__init__([], threading.Event())
        self.jobs = jobs
        self.cached = None
        self.session = (
            os.environ.get("CODEX_THREAD_ID") or "family-" + os.urandom(12).hex()
        )
        self.allow = set(allow)
        live.require(self.allow <= CHECKS.keys())

    def devices(self, refresh=False):
        now = time.monotonic()
        if refresh or self.cached is None or now - self.cached[0] >= 15:
            self.cached = (now, inventory())
        return self.cached[1]

    def call(self, name, a):
        live.require(isinstance(a, dict) and isinstance(name, str))
        if self.jobs and name in self.jobs.names:
            return self.jobs.call(name, a)
        if name == "family_discover":
            live.require(
                set(a) <= {"query", "detail", "refresh"}
                and type(a.get("detail", False)) is bool
                and type(a.get("refresh", False)) is bool
            )
            rows = self.devices(a.get("refresh", False))
            if "query" in a:
                query = a["query"]
                live.require(isinstance(query, str) and 1 <= len(query.strip()) <= 128)
                hits = {x["tool"] for x in route(query, rows)["steps"]}
                rows = [
                    r
                    for r in rows
                    if r["name"] in hits
                    or query.strip().casefold()
                    in " ".join([r["name"], r["summary"], r["group"]]).casefold()
                ]
            result = dict(
                tools=rows
                if a.get("detail")
                else [dict(name=r["name"], available=r["available"]) for r in rows],
                enabled_checks=sorted(self.allow),
            )
            if self.jobs:
                result["jobs"] = self.jobs.describe()
            return result
        if name in ("family_route", "family_preflight"):
            live.require(set(a) == {"task"})
            result = route(a["task"], self.devices())
            hint = local_hint(a["task"], self.session)
            if hint:
                result["memory_hint"] = hint
                if not any(item["tool"] == "memory-use" for item in result["steps"]):
                    result["steps"].insert(
                        0,
                        dict(
                            tool="memory-use",
                            available=True,
                            purpose="Verify relevant local guidance",
                        ),
                    )
                    result["needs_clarification"] = False
            selected = [
                x["tool"]
                for x in result["steps"]
                if x["tool"] in self.allow and x["tool"] != "memory-use"
            ]
            for step in result["steps"]:
                if step["tool"] not in self.allow:
                    step.pop("check", None)
            if name == "family_preflight":
                with ThreadPoolExecutor(max_workers=3) as pool:
                    result["checks"] = list(pool.map(check, selected))
                result["executed"] = bool(selected)
            if self.jobs:
                kinds = {item["tool"] for item in result["steps"]}
                result["candidate_jobs"] = [
                    j
                    for j in self.jobs.describe()
                    if j["kind"] in kinds
                    or j["kind"] + "-use" in kinds
                    or j["kind"] == "adb"
                    and "android-use" in kinds
                ]
            result["next"] = (
                "verify_hint"
                if hint and len(result["steps"]) == 1
                else "clarify_goal"
                if result["needs_clarification"]
                else "resolve_missing"
                if result["missing"]
                else "review_jobs"
                if result.get("candidate_jobs")
                else "family_preflight"
                if name == "family_route" and selected
                else "review_checks"
                if result.get("checks")
                else "use_listed_skills"
            )
            return result
        if name == "family_check":
            live.require(set(a) <= {"tool", "query"})
            if a.get("tool") not in self.allow:
                raise RequestError(
                    "not_enabled",
                    "Use family_discover to see enabled_checks. Host opt-in required.",
                )
            return check(a["tool"], a.get("query"))
        raise RequestError("unknown_tool", "Use tools/list to see the available tools.")

    def respond(self, ok, data):
        r = self.reply(ok, live.encode(data))
        if self.protocol == "2025-06-18":
            r["structuredContent"] = data
        return r

    def invoke(self, method, params):
        if method == "initialize":
            result = super().invoke(method, params)
            result["serverInfo"]["name"] = "use-live-family"
            result["instructions"] = (
                "Start with family_route for a goal. family_discover lists installed adapters and allowed jobs. Planning does not run tasks. Never retry an uncertain action."
            )
            return result
        if method not in ("tools/list", "tools/call"):
            return super().invoke(method, params)
        live.require(self.ready)
        if method == "tools/list":
            tools = []

            def add(name, description, properties, required, read=True):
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
                        annotations=dict(readOnlyHint=read, destructiveHint=not read),
                    )
                )

            add(
                "family_discover",
                "Find local tools by task, name or category. Compact by default. Use detail for adapter types, refresh after installing.",
                dict(
                    query=dict(type="string", minLength=1, maxLength=128),
                    detail=dict(type="boolean"),
                    refresh=dict(type="boolean"),
                ),
                [],
            )
            target = {"task": dict(type="string", minLength=1, maxLength=1024)}
            add(
                "family_route",
                "Start here for cross-app tasks, forms, memory, parcel tracking and multiple devices (查快递、填表、手机协作). Returns ordered steps and matching approved job names. No execution. Omit private details.",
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
            if self.jobs:
                self.jobs.schemas(add)
            return dict(tools=tools)
        try:
            if params["name"] == "family_preflight":
                live.require(bool(self.allow - {"memory-use"}))
            data = self.call(params["name"], params.get("arguments", {}))
            return self.respond(True, data)
        except RequestError as err:
            return self.respond(False, dict(code=err.code, next=err.hint))
        except (RuntimeError, OSError, ImportError, subprocess.SubprocessError):
            return self.respond(
                False,
                dict(
                    code="unavailable",
                    next="Check device readiness and ownership. Do not repeat actions.",
                ),
            )
        except (KeyError, TypeError, ValueError):
            return self.respond(
                False,
                dict(
                    code="invalid_arguments",
                    next="Check tools/list. Invoke only supported parameters.",
                ),
            )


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
    p.add_argument("--catalog", help="trusted job aliases for the MCP server")
    p.add_argument("--execute", action="store_true")
    p.add_argument("--wifi-only", action="store_true")
    p.add_argument("--wifi-apps", action="store_true")
    p.add_argument(
        "--allow-add",
        action="store_true",
        help="let the MCP client register read-only watches at runtime",
    )
    p.add_argument(
        "--wake-ocs",
        metavar="ADDRESS",
        help="message this ocs session (or self) when a job changes or finishes",
    )
    a = p.parse_args(argv)
    if (a.catalog and a.action != "mcp") or (
        not a.catalog and (a.execute or a.wifi_only or a.wifi_apps)
    ):
        p.error("use mcp --catalog FILE to enable jobs")
    if (a.allow_add or a.wake_ocs) and a.action != "mcp":
        p.error("--allow-add and --wake-ocs require mcp")
    if a.wake_ocs and not (a.catalog or a.allow_add):
        p.error("--wake-ocs requires --catalog or --allow-add")
    if a.allow_add and a.wifi_only:
        p.error("--allow-add cannot be combined with --wifi-only")
    if a.wifi_apps and not (a.execute and a.wifi_only):
        p.error("--wifi-apps requires --execute and --wifi-only")
    if a.action == "panel":
        if sys.platform != "darwin":
            p.error("panel requires macOS")
        return panel()
    if a.action == "mcp":
        if a.value or a.query:
            p.error("unexpected argument")
        if a.wifi_apps:
            live.wifi_interpreter()
        wake = None
        if a.wake_ocs:
            from live_wake import Ocs

            try:
                wake = Ocs(a.wake_ocs)
            except (KeyError, ValueError, OSError, subprocess.SubprocessError):
                p.error("ocs receiver unavailable")
        try:
            jobs = (
                Jobs(
                    json.loads(Path(a.catalog).read_text()) if a.catalog else {},
                    a.execute,
                    a.wifi_only,
                    a.wifi_apps,
                    addable=a.allow_add,
                    wake=wake,
                )
                if a.catalog or a.allow_add
                else None
            )
        except (TypeError, ValueError, OSError, KeyError, RecursionError):
            p.error("invalid catalog or unauthorized actions")
        server = Family(a.allow, jobs)
        import signal

        def interrupt(*_):
            raise KeyboardInterrupt()

        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, interrupt)
        try:
            for line in sys.stdin:
                reply = server.handle(line)
                if reply is not None:
                    print(live.encode(reply), flush=True)
        except (BrokenPipeError, KeyboardInterrupt):
            pass
        finally:
            if jobs:
                jobs.shutdown()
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
