"""One local measurement lane; work versions are the durable checkpoints."""

from __future__ import annotations

from threading import Event, Thread
from time import monotonic

from .domain import WorkStatus
from .providers import Providers
from .store import StoreError

RUNNABLE = {
    WorkStatus.CONTRACT_FROZEN,
    WorkStatus.BASELINE_READY,
    WorkStatus.SEARCHING,
    WorkStatus.VERIFYING,
}


class LocalExecutor:
    def __init__(self, store, interval=0.45):
        self.store = store
        self.providers = Providers()
        self.interval = interval
        self.active = None
        self.stop = Event()
        self.worker = None
        self.closed = False

    def _reserve(self, wid, version):
        with self.store.read():
            if self.closed or self.active:
                raise StoreError("本机执行器正忙。")
            work = self.store.get_work(wid)
            if type(version) is not int or work["version"] != version:
                raise StoreError("任务已推进，请刷新后继续。")
            self.active = wid
            self.worker = None
            self.stop.clear()
            return work

    def advance(self, runtime, wid, version, proposal=None):
        with self.store.read():
            work = self.store.get_work(wid)
        profile = (work.get("contract") or {}).get("execution_profile_id")
        if (
            proposal is None
            and profile != "local-agent-run-v1"
            and (
                work["status"] == "baseline_ready"
                or work["status"] == "searching"
                and len(work["candidates"]) == len(work["trials"])
            )
        ):
            proposal = self.providers.propose(self.store, work)
        start = monotonic()
        if profile == "local-agent-run-v1":
            updated = runtime.advance(wid, version, proposal)
            with self.store.write():
                self.store.record_step(wid, version, work["status"], 1000 * (monotonic() - start))
                result = self.store.get_work(wid)
                if "runGraph" in updated:
                    result["runGraph"] = updated["runGraph"]
                return result
        with self.store.write():
            updated = runtime.advance(wid, version, proposal)
            self.store.record_step(wid, version, work["status"], 1000 * (monotonic() - start))
            result = self.store.get_work(wid)
            if "runGraph" in updated:
                result["runGraph"] = updated["runGraph"]
            return result

    def step(self, runtime, wid, version, proposal):
        self._reserve(wid, version)
        try:
            return self.advance(runtime, wid, version, proposal)
        finally:
            with self.store.read():
                self.active = None

    def start(self, runtime, wid, version, proposal):
        work = self._reserve(wid, version)
        try:
            if (
                proposal is not None
                or not work["contract"]
                or not work["contract"]["budget"].get("models")
                or work["status"] == "contract_frozen"
            ):
                work = self.advance(runtime, wid, version, proposal)
            with self.store.read():
                if work["status"] in RUNNABLE and not self.closed:
                    self.worker = Thread(
                        target=self._run, args=(runtime, wid, work["version"]), daemon=True
                    )
                    self.worker.start()
                else:
                    self.active = None
                return work
        except Exception:
            with self.store.read():
                self.active = None
            raise

    def _run(self, runtime, wid, version):
        try:
            while not self.stop.wait(self.interval):
                work = self.advance(runtime, wid, version)
                version = work["version"]
                if work["status"] not in RUNNABLE:
                    break
        except Exception as exc:
            # The failing step rolled back. Record the stop separately from the measurement.
            with self.store.write():
                current = self.store.get_work(wid)
                if current["version"] == version:
                    self.store.add_evidence(
                        wid, "interrupted", {"version": version, "reason": str(exc)}, trusted=False
                    )
                    self.store.update_work_status(wid, WorkStatus(current["status"]))
        finally:
            with self.store.read():
                self.active = None

    def pause(self, wid):
        with self.store.read():
            if self.active != wid:
                raise StoreError("任务已停止，请刷新。")
            self.stop.set()
            worker = self.worker
        if worker:
            worker.join(timeout=0.5)
        with self.store.read():
            return self.store.get_work(wid)

    def close(self):
        self.providers.close()
        with self.store.read():
            self.closed = True
            self.stop.set()
            worker = self.worker
        if worker:
            worker.join()
