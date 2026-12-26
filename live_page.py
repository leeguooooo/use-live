"""Watch one chrome-use tab with short waits that survive navigation and leave the session usable."""

import json
import random
import subprocess
import time
import use_live as live

# chrome-use keeps running a wait after its client is gone, so a slice is also the
# longest time a cancelled watch can hold the session. One evaluate is capped at 8 s.
SLICE_MS = 1500
TEXT_LIMIT = 6000
FAILURES = 3
# How long a text must stay away before it counts as gone. A page that has just
# loaded may still be a skeleton, above all when it is the same page again.
GONE_MS = 700
GONE_MOVED_MS = 1500
GONE_LOADING_MS = 5000
# A page that is refreshed on a timer is only looked at every few seconds.
REFRESHED_GAP = 3

# Reads are throttled in the page: after a mutation at most every 300 ms, and every
# 2 s regardless, because shadow roots and layout changes do not reach the observer.
PROBE = """(force=>{
const d=document,k=Symbol.for("use-live");let s=window[k];
if(!s||s.d!==d){s={d,dirty:true,at:0,v:null,t:""};
new MutationObserver(()=>{s.dirty=true}).observe(d,{subtree:true,childList:true,attributes:true,characterData:true});
Object.defineProperty(window,k,{value:s,configurable:true})}
const now=Date.now();
if(force||s.v===null||(s.dirty&&now-s.at>=300)||now-s.at>=2000){
s.at=now;s.dirty=false;s.t=d.body?d.body.innerText:"";
let x=location.href+"\\n"+s.t+"\\n",n=0;
for(const e of d.querySelectorAll("button,input,select,textarea")){if(++n>2000)break;x+=(e.disabled?1:0)+(e.checked?2:0)}
let a=0xdeadbeef,b=0x41c6ce57;
for(let i=0;i<x.length;i++){const c=x.charCodeAt(i);a=Math.imul(a^c,2654435761);b=Math.imul(b^c,1597334677)}
const v=(a>>>0).toString(16)+(b>>>0).toString(16)+x.length.toString(16);
if(v!==s.v){s.v=v;s.quiet=now}}
return s})"""

# An error page, a network failure or a blank page says nothing about the text.
LOADED = """(()=>{const e=performance.getEntriesByType("navigation")[0];
return document.readyState==="complete"&&/^(https?|file):$/.test(location.protocol)
&&!(e&&e.responseStatus>=400)})()"""

PASSWORD = """[...document.querySelectorAll("input[type=password]")].some(e=>e.checkVisibility())"""

# Never replay a form post, and never reload under someone who is typing.
REFRESH = """((s,d)=>{const a=d.activeElement;
if(d.hasFocus()&&a&&(a.isContentEditable||/^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)))return "busy";
if(!/^(https?|file):$/.test(location.protocol))return "lost";
s.left=true;setTimeout(()=>location.hash?location.reload():location.replace(location.href),0);
return "ok"})"""


def place(url):
    return url.split("#")[0].split("?")[0]


class Page:
    def __init__(self, cli, snapshot, until=None, until_gone=None, reload_every=None):
        self.cli = cli
        self.snapshot = snapshot
        self.until = until
        self.gone = until_gone
        self.every = reload_every
        self.due = None
        self.broken = 0
        self.home = None
        self.login = False
        self.hit = None
        if until is not None:
            self.hit = f"{PROBE}(false).t.includes({json.dumps(until)})"

    def look(self):
        js = (
            f"(s=>JSON.stringify([s.v,s.t.slice(0,{TEXT_LIMIT}),location.href,"
            f"{PASSWORD}]))({PROBE}(true))"
        )
        reply = live.command(self.cli + ["eval", js])
        version, text, url, login = json.loads(reply["data"]["result"])
        live.require(isinstance(version, str) and isinstance(text, str))
        return version, text, url, login

    def text(self):
        return self.look()[1]

    def read(self):
        # Text first: a change between the two reads makes the next wait return at once.
        version, text, url, login = self.look()
        if self.home is None:
            self.home, self.login = url, login
        data = self.snapshot()["data"]
        view = dict(
            origin=data["origin"], snapshot=data["snapshot"], text=text, page=version
        )
        if place(url) != place(self.home):
            view["moved"] = True
        if login and not self.login:
            view["login"] = True
        return view

    def wait(self, condition, ms):
        """True when observed, False on this wait's own deadline. Anything else raises."""
        p = subprocess.run(
            self.cli + ["wait", "--fn", condition, "--timeout", str(ms)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=30,
        )
        reply = json.loads(p.stdout)
        if p.returncode == 0 and reply.get("success") is True:
            return True
        if str(reply.get("error", "")).startswith("Wait timed out after"):
            return False
        raise RuntimeError("wait failed")

    def steady(self, call, stop):
        """Repeat a failed read. Nothing here can act on the page."""
        for left in reversed(range(FAILURES)):
            if stop.is_set():
                raise InterruptedError()
            try:
                return call()
            except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired):
                if not left:
                    raise
                if stop.wait(1):
                    raise InterruptedError()

    def baseline(self, stop):
        if self.gone is not None:
            present = f"{PROBE}(false).t.includes({json.dumps(self.gone)})"
            if not self.steady(lambda: self.wait(present, 3000), stop):
                # Otherwise a misspelled text would count as gone immediately.
                raise LookupError()
        view = self.steady(self.read, stop)
        if self.gone is not None:
            # The page itself times the absence, so a redraw that puts the text
            # back or a page that is still loading starts the count again.
            self.hit = (
                f"(s=>{{const n=performance.now();"
                f'if(!{LOADED}||s.t.trim()===""||s.t.includes({json.dumps(self.gone)}))'
                f"{{s.gone=null;return false}}"
                f"if(s.gone==null)s.gone=n;"
                f"const moved=location.href.split(/[?#]/)[0]!=={json.dumps(place(self.home))};"
                f"return n-s.gone>=(s.gone>10000?{GONE_MS}:moved?{GONE_MOVED_MS}:{GONE_LOADING_MS})"
                f"}})({PROBE}(false))"
            )
        self.schedule()
        return view

    def schedule(self):
        if self.every:
            # Jitter keeps several watches from asking one site at the same moment.
            self.due = time.monotonic() + self.every * random.uniform(0.9, 1.1)

    def refresh(self, stop):
        """Load the page again. True when it is usable; repeated failures raise."""
        self.schedule()
        try:
            reply = live.command(self.cli + ["eval", f"{REFRESH}({PROBE}(false),document)"])
            state = reply["data"]["result"]
            if state == "busy":
                return False
            if state == "lost":
                live.command(self.cli + ["open", self.home])
            settled = (
                f"(s=>!s.left&&{LOADED}&&s.t.trim()!==''"
                f"&&performance.now()>3000&&Date.now()-s.quiet>=1500)({PROBE}(false))"
            )
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if stop.is_set():
                    raise InterruptedError()
                if self.wait(settled, SLICE_MS):
                    self.broken = 0
                    # Count from here, or a slow page is loaded again before it was read.
                    self.schedule()
                    return True
        except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired):
            if stop.wait(1):
                raise InterruptedError()
        self.broken += 1
        self.due = time.monotonic() + min(self.every, 60 * self.broken)
        if self.broken >= FAILURES:
            raise ConnectionError()
        return False

    def follow(self, ms, stop, previous):
        deadline = time.monotonic() + ms / 1000
        condition = (
            self.hit or f"{PROBE}(false).v!=={json.dumps(previous['page'])}"
        )
        while (left := round((deadline - time.monotonic()) * 1000)) > 0:
            if stop.is_set():
                raise InterruptedError()
            if self.due is not None and time.monotonic() >= self.due and self.refresh(stop):
                view = self.steady(self.read, stop)
                if view.get("login"):
                    return view, "signed_out"
            if self.broken:
                # The last refresh did not load. Wait for the next one.
                if stop.wait(min(REFRESHED_GAP, left / 1000)):
                    raise InterruptedError()
                continue
            budget = max(200, min(SLICE_MS, left))
            if not self.steady(lambda: self.wait(condition, budget), stop):
                if self.every and stop.wait(min(REFRESHED_GAP, left / 1000)):
                    raise InterruptedError()
                continue
            view = self.steady(self.read, stop)
            if self.gone is not None and view.get("login"):
                return view, "signed_out"
            return view, "matched" if self.hit else None
        if stop.is_set():
            raise InterruptedError()
        # Without a condition, also compare what the text cannot show.
        return (previous if self.hit else self.steady(self.read, stop)), None
