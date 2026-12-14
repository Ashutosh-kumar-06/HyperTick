"""Docker sandbox worker execution (REQ-5.2, REQ-5.3)."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Callable

import docker
from pymongo import MongoClient

from swarm_consumer.config import ConsumerSettings


def verify_worker_runtime(client: docker.DockerClient, worker_image: str) -> None:
    """Fail before consuming tasks if Docker or the prebuilt worker image is unavailable."""
    try:
        client.ping()
        client.images.get(worker_image)
    except Exception as exc:
        raise RuntimeError("Docker Engine or the configured worker image is unavailable") from exc


def _get_host_data_source(client: docker.DockerClient, fallback: str) -> str:
    container_id = os.environ.get("HOSTNAME")
    if container_id:
        try:
            c = client.containers.get(container_id)
            for m in c.attrs.get("Mounts", []):
                if m.get("Destination") == "/data":
                    return m.get("Source", fallback)
        except Exception:
            pass
    return fallback


def _verify_scratch_volume(client: docker.DockerClient, expected_name: str, mountpoint: str) -> None:
    """Fail early if the consumer path is not backed by the shared Docker volume."""
    container_id = os.environ.get("HOSTNAME")
    if not container_id:
        return  # Local host execution uses the bind-mount fallback below.
    container = client.containers.get(container_id)
    mounts = container.attrs.get("Mounts", [])
    mount = next((item for item in mounts if item.get("Destination") == mountpoint), None)
    if not mount or mount.get("Type") != "volume" or mount.get("Name") != expected_name:
        actual = mount.get("Name", "no named volume") if mount else "no mount"
        raise RuntimeError(
            f"Scratch mount at {mountpoint} is {actual!r}; expected Docker volume {expected_name!r}"
        )


class SandboxRunner:
    def __init__(self, settings: ConsumerSettings):
        self.settings = settings
        self.client = docker.DockerClient(base_url=settings.docker_host)
        self._mongo_client = None

    def report_job_stage(self, task_id: str, stage: str) -> None:
        if self._mongo_client is None:
            self._mongo_client = MongoClient(self.settings.mongodb_url, serverSelectionTimeoutMS=1500)
        database = self._mongo_client.get_default_database()
        if database is None:
            return
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        database.backtest_jobs.update_one(
            {"job_id": task_id},
            {"$set": {"current_stage": stage, "updated_at": now},
             "$push": {"stage_events": {"stage": stage, "at": now, "message": f"{stage.replace('_', ' ').title()} started."}}},
        )

    def run_backtest(
        self,
        strategy_source: str,
        dataset_id: str,
        commission_bps: float = 1.0,
        slippage_bps: float = 0.5,
        risk_free_rate_per_period: float = 0.0,
        return_periods_per_year: float = 0.0,
        progress_callback: Callable[[str], None] | None = None,
    ) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.arrow)?", dataset_id):
            return {
                "status": "runtime_error",
                "stderr": "Invalid dataset ID",
                "stdout": "",
                "exit_code": 1,
                "metrics": None,
            }
        clean_ds_id = dataset_id[:-6] if dataset_id.endswith(".arrow") else dataset_id
        if not clean_ds_id:
            return {
                "status": "runtime_error",
                "stderr": "Invalid dataset ID",
                "stdout": "",
                "exit_code": 1,
                "metrics": None,
            }

        base_scratch = Path(self.settings.worker_scratch_dir)
        use_scratch_volume = base_scratch.exists()
        if use_scratch_volume:
            _verify_scratch_volume(
                self.client,
                self.settings.worker_scratch_volume,
                self.settings.worker_scratch_dir,
            )
        work_dir = Path(tempfile.mkdtemp(prefix="swarm_", dir=base_scratch if use_scratch_volume else None))
        try:
            strategy_path = work_dir / "strategy.cpp"
            strategy_path.write_text(strategy_source, encoding="utf-8")
            so_path = work_dir / "strategy.so"
            work_dir.chmod(0o777)
            strategy_path.chmod(0o644)

            # Normalize dataset id (handle both "foo" and "foo.arrow")
            local_dataset = Path(self.settings.data_dir) / f"{clean_ds_id}.arrow"
            local_dataset = local_dataset.resolve()
            data_root = Path(self.settings.data_dir).resolve()
            if local_dataset.parent != data_root:
                return {
                    "status": "runtime_error",
                    "stderr": "Dataset path escapes the configured data directory",
                    "stdout": "",
                    "exit_code": 1,
                    "metrics": None,
                }
            if not local_dataset.exists():
                return {
                    "status": "runtime_error",
                    "stderr": f"Dataset not found: {local_dataset}",
                    "stdout": "",
                    "exit_code": 1,
                    "metrics": None,
                }

            # Prepare mounts
            host_data = _get_host_data_source(self.client, str(local_dataset.parent))
            host_dataset_file = f"{host_data}/{clean_ds_id}.arrow" if not host_data.endswith(".arrow") else host_data

            if use_scratch_volume:
                volume_map = {
                    self.settings.worker_scratch_volume: {"bind": self.settings.worker_scratch_dir, "mode": "rw"},
                }
                container_so_path = str(so_path)
                container_cpp_path = str(strategy_path)
            else:
                volume_map = {
                    str(work_dir.resolve()): {"bind": "/work", "mode": "rw"},
                }
                container_so_path = "/work/strategy.so"
                container_cpp_path = "/work/strategy.cpp"

            # Compile strategy directly via Docker SDK (no subprocess 'docker' CLI dependency)
            try:
                if progress_callback:
                    progress_callback("compiler")
                compile_cmd = [
                    "-c",
                    f"g++-13 -O3 -shared -fPIC -std=c++20 -I/app/include {container_cpp_path} -o {container_so_path}",
                ]
                compiler = self.client.containers.run(
                    self.settings.worker_image,
                    entrypoint="/bin/bash",
                    command=compile_cmd,
                    volumes=volume_map,
                    user="1000:1000",
                    detach=True,
                    network_mode="none",
                    nano_cpus=int(self.settings.worker_cpu * 1e9),
                    mem_limit=self.settings.worker_memory,
                    pids_limit=self.settings.worker_pids_limit,
                    read_only=True,
                    tmpfs={"/tmp": "rw,noexec,nosuid,size=128m"},
                    cap_drop=["ALL"],
                    security_opt=["no-new-privileges:true"],
                    remove=False,
                )
                try:
                    compiler_result = compiler.wait(timeout=self.settings.compile_timeout_sec)
                    compiler_stdout = compiler.logs(stdout=True, stderr=False)
                    compiler_stderr = compiler.logs(stdout=False, stderr=True)
                except Exception:
                    compiler.kill()
                    compiler.remove(force=True)
                    return {
                        "status": "timeout",
                        "stderr": f"Compilation exceeded {self.settings.compile_timeout_sec}s timeout",
                        "stdout": "",
                        "exit_code": -1,
                        "metrics": None,
                    }
                finally:
                    try:
                        compiler.remove(force=True)
                    except docker.errors.NotFound:
                        pass
                compiler_exit = compiler_result.get("StatusCode", -1)
                if compiler_exit != 0:
                    return {
                        "status": "compile_error",
                        "stderr": compiler_stderr.decode("utf-8", errors="replace"),
                        "stdout": compiler_stdout.decode("utf-8", errors="replace"),
                        "exit_code": compiler_exit,
                        "metrics": None,
                    }
                if not so_path.is_file() or so_path.stat().st_size == 0:
                    raise RuntimeError("Compiler completed without creating a non-empty strategy library")
            except docker.errors.ContainerError as exc:
                return {
                    "status": "compile_error",
                    "stderr": exc.stderr.decode("utf-8", errors="replace") if exc.stderr else str(exc),
                    "stdout": "",
                    "exit_code": exc.exit_status,
                    "metrics": None,
                }
            except Exception as exc:
                return {
                    "status": "compile_error",
                    "stderr": str(exc),
                    "stdout": "",
                    "exit_code": 1,
                    "metrics": None,
                }

            container_name = f"swarm_worker_{uuid.uuid4().hex[:12]}"
            nano_cpus = int(self.settings.worker_cpu * 1e9)

            if progress_callback:
                progress_callback("backtesting_worker")

            worker_volumes = dict(volume_map)
            worker_volumes[host_dataset_file] = {"bind": "/data/dataset.arrow", "mode": "ro"}

            container = self.client.containers.run(
                self.settings.worker_image,
                command=[
                    "/data/dataset.arrow",
                    container_so_path,
                    str(commission_bps),
                    str(slippage_bps),
                    str(risk_free_rate_per_period),
                    str(return_periods_per_year),
                ],
                entrypoint="/usr/local/bin/swarm_worker",
                name=container_name,
                detach=True,
                network_mode="none",
                user="1000:1000",
                mem_limit=self.settings.worker_memory,
                nano_cpus=nano_cpus,
                pids_limit=self.settings.worker_pids_limit,
                read_only=True,
                tmpfs={"/tmp": "rw,noexec,nosuid,size=64m"},
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                volumes=worker_volumes,
                remove=False,
            )

            try:
                result = container.wait(timeout=self.settings.worker_timeout_sec)
            except Exception:
                container.kill()
                container.remove(force=True)
                return {
                    "status": "timeout",
                    "stderr": f"Worker exceeded {self.settings.worker_timeout_sec}s timeout",
                    "stdout": "",
                    "exit_code": -1,
                    "metrics": None,
                }

            stdout = container.logs(stdout=True, stderr=False).decode("utf-8", errors="replace")
            stderr = container.logs(stdout=False, stderr=True).decode("utf-8", errors="replace")
            exit_code = result.get("StatusCode", -1)
            container.remove(force=True)

            status = "success" if exit_code == 0 else "runtime_error"
            if exit_code == 139:
                status = "segfault"

            metrics = None
            if exit_code == 0 and stdout.strip():
                try:
                    line = stdout.strip().splitlines()[-1]
                    if line.startswith("{"):
                        metrics = json.loads(line)
                except json.JSONDecodeError:
                    pass

            return {
                "status": status,
                "stderr": stderr,
                "stdout": stdout,
                "exit_code": exit_code,
                "metrics": metrics,
            }
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
