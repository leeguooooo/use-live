"""Session-scoped tasks. The MCP client selects aliases, never device commands.

With host opt-in it may also register read-only watches, never action steps."""

from live_stream import Stream, valid_name, key, catalog_check
import use_live as live


class RequestError(ValueError):
    def __init__(self, code, hint):
        super().__init__(code)
        self.code = code
        self.hint = hint


WATCH = frozenset(
    "kind target status check expect_label expect_app until until_gone reload_every wait_change_ms samples interval".split()
)


REASONS = {
    "LookupError": "text_not_on_page_at_start",
    "ConnectionError": "unreachable",
    "PhoneReleased": "phone_released",
}


class Jobs:
    names = frozenset(
        "live_run live_status live_cancel live_release live_pause live_resume live_replace".split()
    )

    def __init__(
        self,
        catalog,
        execute=False,
        wifi=False,
        apps=False,
        factory=None,
        addable=False,
        wake=None,
    ):
        live.require(not addable or not (wifi or apps))
        self.specs = None
        self.waker = None
        self.wake_failed = set()
        self.addable = addable
        if addable:
            self.names = self.names | {"live_add"}
        if apps:
            live.require(execute and wifi)
            from wifi_apps import prepare

            self.specs = catalog
            catalog = prepare(catalog)
        catalog = dict(catalog) if isinstance(catalog, dict) else catalog
        plan = catalog_check(catalog, execute, empty=addable)
        live.require(not wifi or all(j["kind"] == "iphone" for j in plan))
        self.catalog = catalog
        self.can_act = execute
        self.wifi = wifi
        self.runs = {}
        self.tasks = {}
        self.held = {}
        self.options = (catalog, execute, self.record, factory, addable)
        self.engine = Stream(*self.options)
        self.blocked = set()
        self.release_failed = False
        self.open = False
        self.execute = any(j.get("steps") for j in catalog.values())
        if wake:
            from live_wake import Waker

            self.waker = Waker(wake, self.undelivered)
            self.engine.waker = self.waker

    def undelivered(self, row, state):
        # Runs on the wake thread. The client learns this from live_status.
        self.wake_failed.add(row["id"])

    def start(self):
        if self.open:
            return
        if self.specs:
            from wifi_apps import bind

            bind(self.engine.plan)
            self.engine.apps = self.specs
        elif self.wifi:
            from wifi_guard import Wifi

            names = {
                j["target"]
                for j in self.catalog.values()
                if j.get("check") != "wireless"
            }
            if names:
                self.engine.wifi = Wifi(names)
        self.engine.__enter__()
        self.open = True

    def close(self):
        if self.open:
            self.engine.close(cancel=True)
            self.open = False

    def shutdown(self):
        try:
            self.close()
        finally:
            if self.waker:
                self.waker.close(flush=False)

    def describe(self):
        return [
            dict(
                job=n,
                kind=j["kind"],
                action=bool(j.get("steps")),
                samples=j.get("samples", 1),
                observe=j.get("check")
                or (
                    "status"
                    if j.get("status")
                    else "change"
                    if "wait_change_ms" in j
                    else "foreground"
                    if "expect_app" in j
                    else "label"
                    if "expect_label" in j
                    else "sample"
                ),
            )
            for n, j in self.catalog.items()
        ]

    def record(self, e):
        # Called under Stream.cv. Keep bounded evidence, never raw pages, inputs or target IDs.
        if e.get("event") == "release_failed":
            self.release_failed = True
        row = self.tasks.get(e.get("id"))
        if row is None:
            return
        event = e["event"]
        if event in ("queued", "started"):
            row["state"] = event
        if event == "data":
            data = e["data"]
            if "error" in data:
                row["phase"] = data.get("phase", "unknown")
                if data["error"] in REASONS:
                    row["reason"] = REASONS[data["error"]]
            view = data.get("full")
            if (
                isinstance(view, dict)
                and self.catalog[row["job"]]["kind"] in live.LOCAL
            ):
                # Already projected by signal_view, no text bodies, names or paths.
                row["summary"] = view
            if isinstance(view, dict):
                for k in (
                    "drivable",
                    "ready",
                    "runner_ready",
                    "attention",
                    "matched",
                    "pid_verified",
                ):
                    if type(view.get(k)) is bool:
                        row[k] = view[k]
            if data.get("patch") is not None:
                row.pop("summary", None)
                for k in (
                    "drivable",
                    "ready",
                    "runner_ready",
                    "attention",
                    "matched",
                    "pid_verified",
                ):
                    row.pop(k, None)
        if event == "done":
            if e["result"] in ("unknown", "interrupted") and e["issued"]:
                self.blocked.add(key(self.catalog[row["job"]]))
            row.update(state=e["result"], finished=True, issued=e["issued"])
            for k in ("samples", "elapsed_ms", "attention", "acknowledged", "moved"):
                if k in e:
                    row[k] = e[k]

    def call(self, name, a):
        live.require(isinstance(a, dict))
        if name == "live_release":
            live.require(not a)
            if self.release_failed:
                raise RequestError(
                    "release_unconfirmed",
                    "Verify the device owner before starting a new session.",
                )
            if not self.open:
                return dict(released=True)
            if not self.engine.wait(0):
                raise RequestError(
                    "still_running", "Finish or cancel outstanding runs first."
                )
            self.close()
            self.engine = Stream(*self.options)
            self.engine.waker = self.waker
            if self.release_failed:
                raise RequestError(
                    "release_unconfirmed",
                    "Verify the device owner before starting a new session.",
                )
            return dict(released=True)
        if name == "live_add":
            return self.add(a)
        if name in ("live_pause", "live_resume"):
            return self.hold(name, a)
        if name == "live_replace":
            live.require(isinstance(a.get("job"), str) and "jobs" not in a)
            a = {k: v for k, v in a.items() if k != "job"} | {"jobs": [a["job"]]}
        fields = {
            "live_run": {"run_id", "jobs", "wait_ms"},
            "live_replace": {"run_id", "jobs", "wait_ms"},
            "live_status": {"run_id", "wait_ms"},
            "live_cancel": {"run_id", "job"},
        }
        live.require(name in fields and set(a) <= fields[name])
        rid = a["run_id"]
        live.require(valid_name(rid) and len(rid) <= 36)
        starts = name in ("live_run", "live_replace")
        wait = a.get("wait_ms", 200 if starts else 0)
        live.require(type(wait) is int and 0 <= wait <= 1500)
        s = self.engine
        with s.cv:
            if starts:
                aliases = a["jobs"]
                live.require(
                    type(aliases) is list
                    and 1 <= len(aliases) <= 8
                    and all(isinstance(n, str) and n in self.catalog for n in aliases)
                )
                if rid in self.runs:
                    if aliases != list(self.runs[rid]):
                        raise RequestError(
                            "run_conflict",
                            "Use live_status for this run. Choose a new ID only for a new task.",
                        )
                else:
                    if len(self.runs) >= 512:
                        raise RequestError(
                            "history_full",
                            "Start a new session after checking pending tasks.",
                        )
                    routes = [key(self.catalog[n]) for n in aliases]
                    if len(set(routes)) != len(routes):
                        raise RequestError(
                            "same_target", "Choose at most one job per device."
                        )
                    if self.release_failed or self.blocked.intersection(routes):
                        raise RequestError(
                            "uncertain",
                            "Inspect the device before starting a new session. Do not replay actions.",
                        )
                    self.start()
                    if any(s.lanes[k].uncertain for k in routes):
                        raise RequestError(
                            "uncertain", "Inspect the device. Do not replay actions."
                        )
                    if any(s.lanes[k].paused for k in routes):
                        raise RequestError(
                            "paused", "Use live_resume before starting another task."
                        )
                    if name == "live_replace":
                        if any(
                            s.lanes[k].active and s.lanes[k].active.issued
                            for k in routes
                        ):
                            raise RequestError(
                                "in_flight",
                                "An action was already sent. Wait for its result, then inspect the device.",
                            )
                    elif any(s.lanes[k].active or s.lanes[k].queue for k in routes):
                        raise RequestError(
                            "busy",
                            "Check the active run before submitting another task.",
                        )
                    self.runs[rid] = batch = {}
                    for i, n in enumerate(aliases):
                        ident = f"{rid}_{i}"
                        self.tasks[ident] = batch[n] = dict(
                            job=n, state="queued", finished=False
                        )
                        s.command(
                            dict(
                                op="replace" if name == "live_replace" else "run",
                                job=n,
                                id=ident,
                            )
                        )
            if rid not in self.runs:
                raise RequestError(
                    "run_missing", "Check run_id and use the original MCP session."
                )
            batch = self.runs[rid]
            if name == "live_cancel":
                live.require(
                    "job" not in a or (isinstance(a["job"], str) and a["job"] in batch)
                )
                for n, r in batch.items():
                    if not r["finished"] and a.get("job", n) == n:
                        s.command(dict(op="cancel", job=n))
            if wait:
                s.cv.wait_for(
                    lambda: all(r["finished"] for r in batch.values()), wait / 1000
                )
            lost = [self.tasks.get(i) for i in self.wake_failed]
            rows = []
            for r in batch.values():
                rows.append(dict(r))
                if any(r is x for x in lost):
                    rows[-1]["wake"] = "undelivered"
            done = all(r["finished"] for r in rows)
            bad = any(
                r["state"]
                in ("unknown", "interrupted", "failed", "timeout", "signed_out")
                for r in rows
            )
            next_step = (
                "live_status"
                if not done
                else "inspect_before_retry"
                if bad
                else "review_results"
            )
            return dict(run_id=rid, finished=done, jobs=rows, next=next_step)

    def add(self, a):
        # The server, not the tool description, enforces that a client adds watches only.
        name = a.get("job")
        spec = {k: v for k, v in a.items() if k != "job"}
        if not self.addable or not set(spec) <= WATCH:
            raise RequestError(
                "watch_only",
                "Only read-only watches can be added. Actions belong in the host catalog.",
            )
        live.require(valid_name(name))
        with self.engine.cv:
            if name in self.catalog:
                if self.catalog[name] != spec:
                    raise RequestError("job_exists", "Choose a new job name.")
                return dict(job=name, added=False)
            catalog_check({name: spec}, False)
            catalog_check(dict(self.catalog, **{name: spec}), self.can_act)
            if self.open:
                try:
                    self.engine.add(name, spec)
                except ValueError as err:
                    raise RequestError(
                        "target_unavailable",
                        "Check that the device is connected and no other process holds it.",
                    ) from err
            self.catalog[name] = spec
            if not self.open:
                self.engine = Stream(*self.options)
                self.engine.waker = self.waker
        return dict(job=name, added=True, next="live_run")

    def hold(self, name, a):
        live.require(set(a) == {"job"} and a["job"] in self.catalog)
        s = self.engine
        with s.cv:
            self.start()
            lane = s.lanes[key(self.catalog[a["job"]])]
            sent = bool(lane.active and lane.active.issued)
            if name == "live_resume" and (
                lane.uncertain or key(self.catalog[a["job"]]) in self.blocked
            ):
                raise RequestError(
                    "uncertain", "Inspect the device. Do not replay actions."
                )
            route = key(self.catalog[a["job"]])
            if name == "live_pause" and not lane.paused:
                # Only a watch can be continued. An action is never sent twice.
                self.held.pop(route, None)
                work = lane.active or (lane.queue[0] if lane.queue else None)
                if work and not self.catalog[work.name].get("steps"):
                    self.held[route] = work.ident
            s.command(dict(op=name.removeprefix("live_"), job=a["job"]))
            reply = dict(job=a["job"], paused=lane.paused, action_already_sent=sent)
            ident = self.held.pop(route, None) if name == "live_resume" else None
            if ident in self.tasks:
                # The stopped attempt may still report. Its ID no longer has a row.
                row = self.tasks.pop(ident)
                fresh = f"r{len(s.seen)}_{ident}"[:48]
                self.tasks[fresh] = row
                for k in ("phase", "reason", "samples", "elapsed_ms", "issued", "acknowledged"):
                    row.pop(k, None)
                row.update(state="queued", finished=False)
                s.command(dict(op="run", job=row["job"], id=fresh))
                reply["continued"] = row["job"]
            return reply

    def schemas(self, add):
        rid = dict(type="string", pattern="^[a-zA-Z][a-zA-Z0-9_-]{0,35}$")
        # Clients cache tools/list, so an enum would hide watches added later.
        job = (
            dict(type="string", pattern="^[a-zA-Z][a-zA-Z0-9_-]{0,47}$")
            if self.addable
            else dict(type="string", enum=list(self.catalog))
        )
        woken = (
            " This session is messaged when a job changes or finishes, so end the turn instead of polling."
            if self.waker
            else ""
        )
        wait = dict(type="integer", minimum=0, maximum=1500)
        add(
            "live_run",
            "Run configured jobs in parallel. Reuse run_id for the same call in this session. Only matched proves the configured condition."
            + woken,
            dict(
                run_id=rid,
                jobs=dict(
                    type="array", items=job, minItems=1, maxItems=8, uniqueItems=True
                ),
                wait_ms=wait,
            ),
            ["run_id", "jobs"],
            not self.execute,
        )
        add(
            "live_status",
            "Read compact run results without issuing actions. Optionally wait up to 1500 ms.",
            dict(run_id=rid, wait_ms=wait),
            ["run_id"],
        )
        add(
            "live_release",
            "Release all idle catalog connections and locks after the last job. Run IDs remain reserved.",
            {},
            [],
            False,
        )
        add(
            "live_cancel",
            "Cancel one job or the remaining run. Already issued device actions cannot be undone.",
            dict(run_id=rid, job=job),
            ["run_id"],
            False,
        )
        add(
            "live_replace",
            "Drop the current and queued work on this job's device and start this job under a new run_id. Refused once an action was sent.",
            dict(run_id=rid, job=job, wait_ms=wait),
            ["run_id", "job"],
            not self.execute,
        )
        add(
            "live_pause",
            "Stop the current and queued work on this job's device and hold new work until live_resume, which continues a running watch. Sent actions cannot be undone.",
            dict(job=job),
            ["job"],
            False,
        )
        add(
            "live_resume",
            "Allow new work on a paused device and continue the watch that was running, from the state it finds now. Actions are never repeated.",
            dict(job=job),
            ["job"],
            False,
        )
        if self.addable:
            number = dict(type="number")
            text = dict(type="string", minLength=1)
            add(
                "live_add",
                "Register a read-only watch while others run, then start it with live_run. Action steps are refused. For a web page use kind chrome with wait_change_ms 10000 and samples 600; add until_gone with the status text now on the page (or until with the expected text) so clocks and ads do not wake you. A page that does not update itself, such as an order history, also needs reload_every (60 to 3600 seconds) and wait_change_ms up to 600000 for a watch of many hours; never reload a page in the middle of a payment. signed_out means the site asked for a login. Kind iphone or android with until or until_gone watches the text on the phone screen.",
                dict(
                    job=job,
                    kind=dict(
                        type="string",
                        enum=["android", "iphone", "chrome", "switch", "adb", "chatgpt"]
                        + sorted(live.LOCAL),
                    ),
                    target=text,
                    status=dict(type="boolean"),
                    check=text,
                    expect_label=text,
                    expect_app=text,
                    until=text,
                    until_gone=text,
                    reload_every=dict(type="integer", minimum=60, maximum=3600),
                    wait_change_ms=dict(type="integer"),
                    samples=dict(type="integer"),
                    interval=number,
                ),
                ["job", "kind", "target"],
                False,
            )
