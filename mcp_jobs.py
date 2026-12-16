"""Session-scoped tasks. The MCP client selects aliases, never device commands."""

from live_stream import Stream, valid_name, key, catalog_check
import use_live as live


class RequestError(ValueError):
    def __init__(self, code, hint):
        super().__init__(code)
        self.code = code
        self.hint = hint


class Jobs:
    def __init__(self, catalog, execute=False, wifi=False, apps=False, factory=None):
        self.specs = None
        if apps:
            live.require(execute and wifi)
            from wifi_apps import prepare

            self.specs = catalog
            catalog = prepare(catalog)
        plan = catalog_check(catalog, execute)
        live.require(not wifi or all(j["kind"] == "iphone" for j in plan))
        self.catalog = catalog
        self.wifi = wifi
        self.runs = {}
        self.tasks = {}
        self.options = (catalog, execute, self.record, factory)
        self.engine = Stream(*self.options)
        self.blocked = set()
        self.release_failed = False
        self.open = False
        self.execute = any(j.get("steps") for j in catalog.values())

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
            for k in ("samples", "elapsed_ms", "attention", "acknowledged"):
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
            if self.release_failed:
                raise RequestError(
                    "release_unconfirmed",
                    "Verify the device owner before starting a new session.",
                )
            return dict(released=True)
        fields = {
            "live_run": {"run_id", "jobs", "wait_ms"},
            "live_status": {"run_id", "wait_ms"},
            "live_cancel": {"run_id", "job"},
        }
        live.require(name in fields and set(a) <= fields[name])
        rid = a["run_id"]
        live.require(valid_name(rid) and len(rid) <= 36)
        wait = a.get("wait_ms", 200 if name == "live_run" else 0)
        live.require(type(wait) is int and 0 <= wait <= 1500)
        s = self.engine
        with s.cv:
            if name == "live_run":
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
                    if any(s.lanes[k].paused or s.lanes[k].uncertain for k in routes):
                        raise RequestError(
                            "uncertain", "Inspect the device. Do not replay actions."
                        )
                    if any(s.lanes[k].active or s.lanes[k].queue for k in routes):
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
                        s.command(dict(op="run", job=n, id=ident))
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
            rows = [dict(r) for r in batch.values()]
            done = all(r["finished"] for r in rows)
            bad = any(
                r["state"] in ("unknown", "interrupted", "failed", "timeout")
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

    def schemas(self, add):
        rid = dict(type="string", pattern="^[a-zA-Z][a-zA-Z0-9_-]{0,35}$")
        job = dict(type="string", enum=list(self.catalog))
        wait = dict(type="integer", minimum=0, maximum=1500)
        add(
            "live_run",
            "Run configured jobs in parallel. Reuse run_id for the same call in this session. Only matched proves the configured condition.",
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
