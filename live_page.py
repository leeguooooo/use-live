"""Watch one chrome-use tab with short waits that survive navigation and leave the session usable."""

import json
import subprocess
import time
import use_live as live

# chrome-use keeps running a wait after its client is gone, so a slice is also the
# longest time a cancelled watch can hold the session. One evaluate is capped at 8 s.
SLICE_MS = 1500
TEXT_LIMIT = 6000
FAILURES = 3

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
s.v=(a>>>0).toString(16)+(b>>>0).toString(16)+x.length.toString(16)}
return s})"""


class Page:
    def __init__(self, cli, snapshot, until=None, until_gone=None):
        self.cli = cli
        self.snapshot = snapshot
        self.until = until
        self.gone = until_gone
        self.hit = None
        if until is not None:
            self.hit = f"{PROBE}(false).t.includes({json.dumps(until)})"
        elif until_gone is not None:
            # A page that is still loading has not lost the text yet.
            self.hit = (
                f'(s=>document.readyState==="complete"&&s.t.trim()!==""'
                f"&&!s.t.includes({json.dumps(until_gone)}))({PROBE}(false))"
            )

    def text(self):
        js = f"(s=>JSON.stringify([s.v,s.t.slice(0,{TEXT_LIMIT})]))({PROBE}(true))"
        reply = live.command(self.cli + ["eval", js])
        version, text = json.loads(reply["data"]["result"])
        live.require(isinstance(version, str) and isinstance(text, str))
        return version, text

    def read(self):
        # Text first: a change between the two reads makes the next wait return at once.
        version, text = self.text()
        data = self.snapshot()["data"]
        return dict(
            origin=data["origin"], snapshot=data["snapshot"], text=text, page=version
        )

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
        return self.steady(self.read, stop)

    def follow(self, ms, stop, previous):
        deadline = time.monotonic() + ms / 1000
        condition = (
            self.hit or f"{PROBE}(false).v!=={json.dumps(previous['page'])}"
        )
        while (left := round((deadline - time.monotonic()) * 1000)) > 0:
            budget = max(200, min(SLICE_MS, left))
            if not self.steady(lambda: self.wait(condition, budget), stop):
                continue
            if self.gone is not None:
                # A redraw can drop the text for a moment.
                if stop.wait(0.7):
                    raise InterruptedError()
                if not self.steady(lambda: self.wait(condition, 200), stop):
                    continue
            return self.steady(self.read, stop), self.hit is not None
        if stop.is_set():
            raise InterruptedError()
        # Without a condition, also compare what the text cannot show.
        return (previous if self.hit else self.steady(self.read, stop)), False
