"""CompShare CLI v1 JSON adapter. Callers decide authorization and job ownership.

Only the CLI resolves the user's local credentials. Never pass keys on argv,
serialize the raw provider envelope or retry an ambiguous write.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal, InvalidOperation
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
from typing import Any

from octopus.sources import SourceError

Record = dict[str, Any]


class CompShareError(SourceError):
    """Public, bounded error which does not carry provider text or raw argv."""


class PurchaseUnconfirmed(CompShareError):
    """Reconcile the inventory before attempting another purchase."""


class CompShareTimeout(CompShareError, TimeoutError):
    """The local CLI budget expired. Remote state is unknown."""


def validate_instance_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"(?:uhost|cpod)-[A-Za-z0-9][A-Za-z0-9-]{0,62}", value):
        raise CompShareError("Invalid CompShare instance ID")
    return value


def _token(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise CompShareError("Invalid CompShare identifier")
    return value


def _cli() -> str:
    # GUI hosts often don't inherit the interactive shell's uv tool bin.
    name = "compshare.exe" if os.name == "nt" else "compshare"
    path = Path.home() / ".local" / "bin" / name
    if path.is_file() and os.access(path, os.X_OK):
        return str(path)
    located = shutil.which(name)
    if not located or not os.path.isabs(located):
        raise CompShareError("Install compshare-cli to use CompShare")
    return located


def _record(value: Any) -> Record:
    if not isinstance(value, dict):
        raise CompShareError("Malformed CompShare response")
    return value


def _rows(value: Any) -> list[Record]:
    if not isinstance(value, list):
        raise CompShareError("Missing CompShare result list")
    return [_record(item) for item in value]


def _label(value: Any) -> str:
    return "".join(c for c in value[:128] if c.isprintable()) if isinstance(value, str) else ""


def _positive(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= 2**31 - 1:
        raise CompShareError("Expected a positive integer in the CompShare specification")
    return value


async def _run(*args: str, timeout: float = 60) -> Record:
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise CompShareError("Expected a positive CompShare timeout")
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env.update(COMPSHARE_INSIGHTS_URL="", PYTHONDONTWRITEBYTECODE="1")
    try:
        proc = await asyncio.create_subprocess_exec(
            _cli(),
            "--json",
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
        try:
            raw, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except (TimeoutError, asyncio.CancelledError):
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.wait()
            raise
        payload = _record(json.loads(raw))
    except TimeoutError:
        raise CompShareTimeout("CompShare timeout. Check remote state before retrying") from None
    except (ValueError, OSError, RecursionError):
        raise CompShareError("Unable to run CompShare CLI or parse its response") from None
    if payload.get("schema_version") != "1":
        raise CompShareError("Unsupported CompShare CLI response schema")
    if payload.get("ok") is True and proc.returncode == 0:
        return _record(payload.get("data"))
    # Only a non-zero remote command is a transport success. Discard CLI errors,
    # including diagnostic messages which can quote credentials or full commands.
    if args[:2] == ("instance", "ssh") and payload.get("ok") is False:
        error = _record(payload.get("error"))
        if error.get("code") == "remote_exit_nonzero":
            details = _record(error.get("details"))
            if details.get("phase") == "remote_command" and details.get("exit_code") == proc.returncode:
                return details
    raise CompShareError("CompShare CLI failed. Verify credentials, connectivity and instance state")


async def status() -> Record:
    """Offline presence and credential-source check, not a cloud login test."""
    result = dict(installed=False, configured=False, version=None, credential_source="unknown")
    try:
        version = (await _run("version", timeout=10)).get("version")
        if not isinstance(version, str) or not re.fullmatch(r"[0-9][0-9A-Za-z.+-]{0,48}", version):
            return result
        result.update(installed=True, version=version)
        source = (await _run("config", "list", timeout=10)).get("credential_source")
        if source in ("profile", "environment", "mixed", "unconfigured", "incomplete"):
            result.update(credential_source=source, configured=source in ("profile", "environment", "mixed"))
    except CompShareError:
        pass
    return result


async def instances() -> list[Record]:
    rows = _rows((await _run("instance", "list", "--all")).get("items"))
    return [
        dict(
            instance_id=validate_instance_id(row.get("UHostId")),
            state=_label(row.get("State")),
            gpu_type=_label(row.get("GpuType")),
            gpu_count=row.get("GPU") if type(row.get("GPU")) is int else None,
            region=_label(row.get("Region")),
            zone=_label(row.get("Zone")),
            charge_type=_label(row.get("ChargeType")),
        )
        for row in rows
    ]


async def zones() -> list[Record]:
    return [
        dict(region=_token(row.get("Region")), zone=_token(row.get("Zone")))
        for row in _rows((await _run("instance", "zones")).get("items"))
    ]


def _location(region: str, zone: str) -> tuple[str, ...]:
    return "--region", _token(region), "--zone", _token(zone)


async def images(region: str, zone: str) -> list[Record]:
    data = await _run("image", "list", "--source", "platform", *_location(region, zone), "--all")
    return [
        dict(
            image_id=_token(row.get("CompShareImageId")),
            name=_label(row.get("Name")),
            state=_label(row.get("Status")),
        )
        for row in _rows(data.get("items"))
    ]


def _selection(region: str, zone: str, gpu: str, image: str) -> tuple[str, ...]:
    return (*_location(region, zone), "--gpu", _token(gpu), "--image", _token(image), "--charge", "Postpay")


async def capacity(region: str, zone: str, gpu: str, image: str) -> list[Record]:
    """The CLI's --available filter affects its table, not its JSON response."""
    data = await _run(
        "instance",
        "search",
        *_selection(region, zone, gpu, image),
        "--disk",
        "100GiB",
        "--available",
        timeout=90,
    )
    inventory = _record(data.get("Inventory"))
    return [
        dict(
            region=region,
            zone=zone,
            gpu_type=gpu,
            image_id=image,
            available=True,
            gpu_count=_positive(row.get("Gpu")),
            cpu=_positive(row.get("Cpu")),
            memory_gib=_positive(row.get("Mem")),
            disk_gib=100,
        )
        for row in _rows(inventory.get(gpu, []))
        if row.get("ResourceEnough") is True
    ]


def _money(value: Any) -> Decimal:
    try:
        number = Decimal(str(value))
    except (ValueError, InvalidOperation):
        raise CompShareError("Invalid CompShare price") from None
    if not number.is_finite() or not 0 <= number < Decimal("1e12"):
        raise CompShareError("Invalid CompShare price")
    return number


def _cost(data: Record) -> Decimal:
    details = _rows(_record(data.get("price")).get("PriceDetails"))
    if len(details) != 1 or details[0].get("ChargeType") != "Postpay":
        raise CompShareError("Expected one CompShare Postpay price")
    row = details[0]
    return _money(row.get("Instance")) + sum(
        _money(row.get(key, 0)) for key in ("Disks", "SystemDisks", "CompShareImage")
    )


def _plan(
    region: str, zone: str, gpu: str, image: str, count: int, cpu: int, memory_gib: int, disk_gib: int
) -> tuple[str, ...]:
    return (
        "instance",
        "create",
        *_selection(region, zone, gpu, image),
        "--count",
        str(_positive(count)),
        "--cpu",
        str(_positive(cpu)),
        "--memory",
        f"{_positive(memory_gib)}GiB",
        "--disk",
        f"{_positive(disk_gib)}GiB",
        "--image-source",
        "platform",
        "--max-count",
        "1",
    )


async def quote(
    region: str, zone: str, gpu: str, image: str, count: int, cpu: int, memory_gib: int, disk_gib: int = 100
) -> Record:
    args = _plan(region, zone, gpu, image, count, cpu, memory_gib, disk_gib)
    data = await _run(*args, "--dry-run", timeout=120)
    capacity_row = _record(data.get("capacity"))
    spec = _record(data.get("selection"))
    expected = {
        "Region": region,
        "Zone": zone,
        "GpuType": gpu,
        "CompShareImageId": image,
        "GPU": count,
        "CPU": cpu,
        "Memory": memory_gib * 1024,
        "ChargeType": "Postpay",
        "MaxCount": 1,
    }
    if (
        data.get("dry_run") is not True
        or capacity_row.get("ResourceEnough") is not True
        or any(spec.get(key) != value for key, value in expected.items())
        or (capacity_row.get("Gpu"), capacity_row.get("Cpu"), capacity_row.get("Mem"))
        != (count, cpu, memory_gib)
    ):
        raise CompShareError("CompShare capacity or quote does not match the requested specification")
    return dict(
        region=region,
        zone=zone,
        gpu_type=gpu,
        gpu_count=count,
        cpu=cpu,
        memory_gib=memory_gib,
        disk_gib=disk_gib,
        image_id=image,
        price_cny=float(_cost(data)),
        currency="CNY",
        charge_type="Postpay",
        dry_run=True,
        available=True,
    )


async def create(
    region: str,
    zone: str,
    gpu: str,
    image: str,
    count: int,
    cpu: int,
    memory_gib: int,
    disk_gib: int,
    max_price: float,
) -> Record:
    """One confirmed purchase. Return the ID immediately; poll instances for readiness."""
    cap = _money(max_price)
    if cap <= 0 or cap.as_tuple().exponent < -2:
        raise CompShareError("Expected a positive CNY limit with at most two decimal places")
    terms = (region, zone, gpu, image, count, cpu, memory_gib, disk_gib)
    preview = await quote(*terms)
    if _money(preview["price_cny"]) > cap:
        raise CompShareError("CompShare price exceeds the approved maximum")
    try:
        data = await _run(*_plan(*terms), "--max-price", format(cap, "f"), "--yes", "--no-wait", timeout=150)
        result = _record(data.get("instance"))
        ids = result.get("UHostIds") or result.get("UHostId")
        ids = [ids] if isinstance(ids, str) else ids
        if not isinstance(ids, list) or len(ids) != 1:
            raise CompShareError("Expected one instance")
        instance_id = validate_instance_id(ids[0])
    except Exception:
        raise PurchaseUnconfirmed("CompShare creation unconfirmed. Check inventory before retrying") from None
    # Preserve the ID even if the provider omits the final fee breakdown.
    try:
        price = float(_cost(data))
    except CompShareError:
        return dict(preview, dry_run=False, instance_id=instance_id, price_source="estimate")
    return dict(preview, dry_run=False, instance_id=instance_id, price_cny=price, price_source="receipt")


async def stop(instance_id: str) -> Record:
    """Power off one explicitly selected instance. Never delete a disk or instance."""
    target = validate_instance_id(instance_id)
    data = await _run("instance", "stop", target, "--yes", "--wait", "--timeout", "180", timeout=225)
    rows = _rows(data.get("succeeded"))
    if len(rows) == 1 and not data.get("failed") and rows[0].get("instance") == target:
        final = _rows(_record(rows[0].get("final")).get("UHostSet"))
        if len(final) == 1 and final[0].get("UHostId") == target and final[0].get("State") == "Stopped":
            return dict(instance_id=target, state="Stopped")
    raise CompShareError("CompShare shutdown unconfirmed. Query instance state")


async def ssh(instance_id: str, command: str, timeout: float = 30) -> tuple[int, str, str]:
    """Transport layer only: stdout/stderr are raw remote program output."""
    target = validate_instance_id(instance_id)
    if not isinstance(command, str) or not command.strip() or "\x00" in command:
        raise CompShareError("Invalid CompShare remote command")
    data = await _run(
        "instance",
        "ssh",
        target,
        "--no-cache",
        "--no-wait",
        "--connect-timeout",
        "10",
        "--",
        "bash",
        "-lc",
        command,
        timeout=timeout,
    )
    code, out, err = data.get("exit_code"), data.get("stdout"), data.get("stderr")
    if (
        data.get("instance") != target
        or type(code) is not int
        or not 0 <= code < 255
        or not isinstance(out, str)
        or not isinstance(err, str)
    ):
        raise CompShareError("Invalid CompShare SSH result")
    return code, out, err


async def copy(
    instance_id: str, local: str | Path, remote: str, upload: bool = True, timeout: float = 300
) -> None:
    target = validate_instance_id(instance_id)
    if (
        not isinstance(remote, str)
        or not re.fullmatch(r"/[A-Za-z0-9_./+-]+", remote)
        or ".." in PurePosixPath(remote).parts
        or type(upload) is not bool
    ):
        raise CompShareError("Expected a safe absolute remote path")
    source = str(Path(local).expanduser().absolute())
    pair = (source, ":" + remote) if upload else (":" + remote, source)
    data = await _run("instance", "cp", target, "--no-cache", *pair, timeout=timeout)
    if data.get("instance") != target or data.get("exit_code") != 0:
        raise CompShareError("CompShare transfer not confirmed")


SOURCE_NAME = "compshare"
SOURCE_API = 1
