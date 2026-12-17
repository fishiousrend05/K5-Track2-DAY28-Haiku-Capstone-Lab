"""sandbox-runner: chạy mã Python không tin cậy, MỖI LẦN một container tạm, cô lập tối đa.

    uvicorn day28.sandbox.runner:app --host 0.0.0.0 --port 8000
Chỉ trên sandbox-net (internal, không publish cổng); POST /run và GET /probe cần `Bearer SANDBOX_TOKEN`.
Người gọi chỉ gửi `code`: image, mount, mạng, giới hạn đều cố định ở đây.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager

import docker
from docker.errors import APIError, ImageNotFound, NotFound
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field
from requests.exceptions import ConnectionError as ReqConnectionError, ReadTimeout

from ..common.auth import bearer_dependency
from ..common.settings import env

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("day28.sandbox")

IMAGE = env("SANDBOX_IMAGE",
            "python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016")
LABEL = "vin-day28.sandbox"
TIMEOUT_S = 10
MAX_STDOUT, MAX_STDERR = 4000, 2000
SEM = asyncio.Semaphore(2)

RUNS = Counter("day28_sandbox_runs_total", "Lần chạy sandbox theo kết quả", ["outcome"])
RUN_SECONDS = Histogram("day28_sandbox_run_seconds", "Thời gian một lần chạy sandbox", buckets=(0.5, 1, 2, 3, 5, 8, 12, 20))
BUSY = Counter("day28_sandbox_rejected_busy_total", "Yêu cầu bị từ chối vì đủ 2 lần chạy song song")

state: dict = {}


def _client() -> docker.DockerClient:
    return docker.DockerClient(base_url="unix:///var/run/docker.sock", timeout=30)


def _runtime(cl: docker.DockerClient) -> str:
    return "runsc" if "runsc" in (cl.info().get("Runtimes") or {}) else "runc"


def _cleanup(cl: docker.DockerClient) -> int:
    n = 0
    for c in cl.containers.list(all=True, filters={"label": LABEL}):
        try:
            c.remove(force=True)
            n += 1
        except (NotFound, APIError):
            pass
    return n


@asynccontextmanager
async def lifespan(_: FastAPI):
    cl = _client()
    try:
        cl.images.get(IMAGE)
    except ImageNotFound:
        log.info("kéo image sandbox %s", IMAGE)          # daemon kéo, bản thân runner không có Internet
        await asyncio.to_thread(cl.images.pull, IMAGE)
    state["runtime"] = _runtime(cl)
    removed = _cleanup(cl)
    log.info("sandbox-runner sẵn sàng runtime=%s image=%s dọn %d container sót", state["runtime"], IMAGE, removed)
    cl.close()
    yield


app = FastAPI(title="vin-day28 sandbox-runner", version="1.0", lifespan=lifespan)
auth = Depends(bearer_dependency(env("SANDBOX_TOKEN")))


class RunReq(BaseModel):
    code: str = Field(min_length=1, max_length=8000)


def _cut(b: bytes, n: int, tail: bool = False) -> str:
    """stdout giữ phần đầu; stderr giữ phần CUỐI (dòng lỗi thật của traceback nằm ở cuối)."""
    s = b.decode("utf-8", "replace")
    if len(s) <= n:
        return s
    return "(đã cắt bớt)…\n" + s[-n:] if tail else s[:n] + "\n…(đã cắt bớt)"


def _run_blocking(code: str) -> dict:
    cl = _client()
    name = f"sbx-{uuid.uuid4().hex[:12]}"
    c = None
    t0 = time.perf_counter()
    try:
        c = cl.containers.create(
            IMAGE, ["python", "-I", "-c", code], name=name, labels={LABEL: "1"},
            runtime=state["runtime"], network_mode="none", read_only=True, user="65534:65534",
            cap_drop=["ALL"], security_opt=["no-new-privileges:true"], pids_limit=64,
            mem_limit="128m", memswap_limit="128m", nano_cpus=500_000_000,
            tmpfs={"/tmp": "rw,noexec,nosuid,size=16m"}, working_dir="/tmp",
            environment={"HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"},
            stdin_open=False, tty=False, detach=True)
        c.start()
        timed_out = False
        try:
            exit_code = c.wait(timeout=TIMEOUT_S)["StatusCode"]
        except (ReadTimeout, ReqConnectionError):
            timed_out = True
            try:
                c.kill()
            except APIError:
                pass
            exit_code = 137
        c.reload()
        oom = bool(c.attrs.get("State", {}).get("OOMKilled"))
        out = {"exit_code": exit_code, "timed_out": timed_out, "oom_killed": oom,
               "stdout": _cut(c.logs(stdout=True, stderr=False), MAX_STDOUT),
               "stderr": _cut(c.logs(stdout=False, stderr=True), MAX_STDERR, tail=True),
               "runtime": state["runtime"], "duration_ms": int((time.perf_counter() - t0) * 1000)}
        outcome = "timeout" if timed_out else "oom" if oom else "ok" if exit_code == 0 else "error"
        return out | {"outcome": outcome}
    finally:
        if c is not None:
            try:
                c.remove(force=True)
            except (NotFound, APIError):
                pass
        cl.close()


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "runtime": state.get("runtime")}


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/run", dependencies=[auth])
async def run(req: RunReq) -> dict:
    if SEM.locked():
        BUSY.inc()
        raise HTTPException(429, "sandbox đang bận (tối đa 2 lần chạy song song)")
    async with SEM:
        t0 = time.perf_counter()
        try:
            res = await asyncio.to_thread(_run_blocking, req.code)
        except APIError as e:
            RUNS.labels("error").inc()
            log.warning("docker lỗi: %s", e.explanation)
            raise HTTPException(502, "không tạo được container sandbox") from None
        RUN_SECONDS.observe(time.perf_counter() - t0)
    outcome = res.pop("outcome")
    RUNS.labels(outcome).inc()
    log.info("run outcome=%s exit=%s ms=%s", outcome, res["exit_code"], res["duration_ms"])
    return res


@app.get("/probe", dependencies=[auth])
async def probe() -> dict:
    """Bằng chứng cô lập: runtime, kernel host, và cấu hình THẬT của một container sandbox (đọc lại qua inspect)."""
    def go() -> dict:
        cl = _client()
        info = cl.info()
        c = cl.containers.create(IMAGE, ["python", "-c", "pass"], labels={LABEL: "1"}, runtime=state["runtime"],
                                 network_mode="none", read_only=True, user="65534:65534", cap_drop=["ALL"],
                                 security_opt=["no-new-privileges:true"], pids_limit=64, mem_limit="128m",
                                 memswap_limit="128m", nano_cpus=500_000_000,
                                 tmpfs={"/tmp": "rw,noexec,nosuid,size=16m"})
        try:
            hc = c.attrs["HostConfig"]
            return {"runtime": state["runtime"], "available_runtimes": sorted((info.get("Runtimes") or {}).keys()),
                    "gvisor": state["runtime"] == "runsc", "kernel": info.get("KernelVersion"),
                    "image": IMAGE, "timeout_s": TIMEOUT_S,
                    "container": {"network_mode": hc.get("NetworkMode"), "read_only_rootfs": hc.get("ReadonlyRootfs"),
                                  "cap_drop": hc.get("CapDrop"), "security_opt": hc.get("SecurityOpt"),
                                  "pids_limit": hc.get("PidsLimit"), "memory": hc.get("Memory"),
                                  "memory_swap": hc.get("MemorySwap"), "nano_cpus": hc.get("NanoCpus"),
                                  "user": c.attrs["Config"].get("User"), "tmpfs": hc.get("Tmpfs")}}
        finally:
            c.remove(force=True)
            cl.close()
    return await asyncio.to_thread(go)
