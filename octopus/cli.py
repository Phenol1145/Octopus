"""Cross-platform command line for the Octopus compute registry and job services."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import asyncio
import json
import math
import os
from pathlib import Path
import re
import shlex
import sys

from octopus import __version__, sources
from octopus.colab import is_colab_cli_node
from octopus.cost import CostLedger
from octopus.filelock import interprocess_lock
from octopus.jobs import JobManager
from octopus.models import ComputeNode, SlurmJobSpec, compshare_instance_id
from octopus.providers import ProviderRegistry
from octopus.registry import NodeRegistry
from octopus.sync import sync_files
from octopus.telemetry import probe_fleet
from octopus.transport import SSHTransport
from octopus.workspace import (
    WorkspaceContext,
    check_cooperative_action,
    filter_visible_resources,
    stamp_ownership,
)


class UsageError(Exception):
    """User-facing errors without subprocess output or credentials."""


def default_data_dir() -> Path:
    if os.environ.get("OCTOPUS_DATA_DIR"):
        return Path(os.environ["OCTOPUS_DATA_DIR"]).expanduser()
    standard = Path.home() / ".octopus"
    plugin = Path.home() / ".gemini/antigravity/plugin_data/octopus"
    if (plugin / "nodes.json").is_file() and not (standard / "nodes.json").exists():
        return plugin
    return standard


def _name(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,126}", value):
        raise argparse.ArgumentTypeError("expected a name with letters, numbers, dot, dash or underscore")
    return value


def _positive(value: str) -> int:
    if int(value) < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return int(value)


def _price(value: str) -> float:
    n = float(value)
    if not math.isfinite(n) or n <= 0:
        raise argparse.ArgumentTypeError("expected a positive finite price")
    return n


def _indices(value: str) -> list[int]:
    if not re.fullmatch(r"[0-9]+(,[0-9]+)*", value):
        raise argparse.ArgumentTypeError("expected GPU indices such as 0,1")
    indices = [int(v) for v in value.split(",")]
    if len(set(indices)) != len(indices):
        raise argparse.ArgumentTypeError("repeated GPU index")
    return indices


def _confirm(p):
    p.add_argument("--yes", action="store_true", help="Apply this operation. Omit for a preview.")


def _subcommands(parser, dest="action"):
    return parser.add_subparsers(dest=dest, required=True, parser_class=CommandParser)


class CommandParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)


def parser():
    p = CommandParser(prog="octopus-cli", description=__doc__)
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    p.add_argument("--json", action="store_true", help="Emit a single compact JSON object")
    p.add_argument("--data-dir", type=Path, default=default_data_dir())
    p.add_argument("--agent-id")
    p.add_argument("--workspace-mode", choices=["public", "private"])
    p.add_argument("--workspace-id")
    groups = _subcommands(p, "group")
    source = _subcommands(groups.add_parser("source", help="Inspect independently installed source plugins"))
    source.add_parser("list", help="List local sources without executing plugin code")
    source.add_parser(
        "check", help="Check plugin compatibility without contacting the provider"
    ).add_argument("name", type=_name)
    groups.add_parser("providers", help="List built-in and local provider profiles")
    groups.add_parser("cost", help="Local estimates for visible billing sessions")
    node = _subcommands(groups.add_parser("node", help="Register existing resources and list nodes"))
    node.add_parser("list")
    add = node.add_parser("add", help="Add an existing endpoint locally without connecting")
    add.add_argument("name", type=_name)
    add.add_argument("provider", type=_name, help="compshare, colab, ssh, slurm or SSH rental provider")
    add.add_argument("target", type=_name, help="Instance ID, Colab session, SSH host or SSH alias")
    add.add_argument("--user", type=_name, help="Specify an SSH user for a hostname instead of an alias")
    add.add_argument("--port", type=_positive)
    add.add_argument("--workdir")
    add.add_argument("--hourly-rate", type=_price)
    gpus = groups.add_parser("gpu", help="Probe selected nodes in parallel")
    gpus.add_argument("nodes", nargs="*")
    gpus.add_argument("--all", action="store_true", help="Probe all visible direct nodes")
    sync = groups.add_parser("sync", help="Push or pull files. The local path always comes first.")
    sync.add_argument("direction", choices=["push", "pull"])
    sync.add_argument("node")
    sync.add_argument("local")
    sync.add_argument("remote")
    _confirm(sync)
    job = _subcommands(groups.add_parser("job", help="Manage detached jobs on direct nodes"))
    job.add_parser("list", help="Read saved states without connecting")
    for sub in ("status", "logs", "stop"):
        cmd = job.add_parser(sub)
        cmd.add_argument("job")
        if sub == "stop":
            _confirm(cmd)
        if sub == "logs":
            cmd.add_argument("--lines", type=_positive, default=50)
    cmd = job.add_parser("submit", usage="%(prog)s NODE --gpus 0 [--yes] -- PROGRAM [ARGS...]")
    cmd.add_argument("node")
    cmd.add_argument("--gpus", required=True, type=_indices)
    cmd.add_argument("--name", type=_name, default="training")
    cmd.add_argument("--workdir")
    _confirm(cmd)
    slurm = _subcommands(groups.add_parser("slurm", help="Manage jobs on Slurm login nodes"))
    for sub in ("partitions", "queue", "submit", "cancel"):
        cmd = slurm.add_parser(sub)
        cmd.add_argument("node")
        if sub == "cancel":
            cmd.add_argument("job", type=_positive)
            _confirm(cmd)
        if sub == "submit":
            cmd.add_argument("--name", type=_name, default="training")
            cmd.add_argument("--partition", type=_name)
            cmd.add_argument("--gpus", type=_positive, default=1)
            cmd.add_argument("--time", default="01:00:00", help="HH:MM:SS")
            cmd.add_argument("--workdir")
            _confirm(cmd)
    cs = _subcommands(groups.add_parser("compshare", help="CompShare inventory, hourly quotes and lifecycle"))
    cs.add_parser("status", help="Inspect local CLI and credential presence without a cloud request")
    cs.add_parser("instances")
    cs.add_parser("zones")
    for sub in ("images", "capacity", "quote", "create"):
        cmd = cs.add_parser(sub)
        cmd.add_argument("--region", required=True, type=_name)
        cmd.add_argument("--zone", required=True, type=_name)
        if sub != "images":
            cmd.add_argument("--gpu", required=True, type=_name)
            cmd.add_argument("--image", required=True, type=_name)
        if sub in ("quote", "create"):
            cmd.add_argument("--count", type=_positive, default=1, help="GPUs per instance")
            cmd.add_argument("--cpu", type=_positive, required=True)
            cmd.add_argument("--memory-gib", type=_positive, required=True)
            cmd.add_argument("--disk-gib", type=_positive, default=100)
        if sub == "create":
            cmd.add_argument("--node", required=True, type=_name, help="New local node name")
            cmd.add_argument("--max-price", required=True, type=_price, help="Maximum Postpay quote in CNY")
            _confirm(cmd)
    stop = cs.add_parser("stop", help="Stop a registered instance and preserve its disks")
    stop.add_argument("node")
    _confirm(stop)
    return p


def _node(n):
    return dict(
        node_id=n.node_id,
        provider=n.provider,
        role=n.role,
        hourly_rate=n.cost_policy.hourly_rate,
        currency=n.cost_policy.currency,
        billing_mode=n.cost_policy.billing_mode,
    )


def _job(j):
    return dict(
        job_id=j.job_id,
        node_id=j.node_id,
        status=j.status,
        gpu_indices=j.gpu_indices,
        started_at=j.started_at,
        finished_at=j.finished_at,
        exit_code=j.exit_code,
    )


def _command(argv):
    if not argv or not argv[0] or any("\x00" in arg for arg in argv):
        raise UsageError("Supply the executable and arguments after --")
    return shlex.join(argv)


def _source(node):
    if node.auth_type.startswith("source:"):
        return node.auth_type[7:]
    if node.provider in sources.OPTIONAL:
        return node.provider
    if is_colab_cli_node(node):
        return "colab"
    if node.auth_type == "compshare_cli":
        return "compshare"
    return "ssh"


def _check_source(node):
    name = _source(node)
    if name != "ssh":
        sources.require(name)
    return node


class Fleet:
    def __init__(self, args, runner=None):
        self.path = args.data_dir.expanduser()
        self.ws = WorkspaceContext.from_env_and_args(args.agent_id, args.workspace_mode, args.workspace_id)
        self.owners = dict(
            owner_agent=self.ws.agent_id, workspace_id=self.ws.workspace_id, visibility=self.ws.workspace_mode
        )
        self.nodes = NodeRegistry(self.path)
        self.profiles = ProviderRegistry(self.path)
        self.jobs = JobManager(self.path)
        self.ledger = CostLedger(self.path)
        self.runner = runner or SSHTransport(self.path)

    @contextmanager
    def operation(self, resource):
        # An exclusive reservation covers the entire asynchronous check and write.
        # A killed process leaves a visible marker for manual reconciliation.
        digest = hashlib.sha256(resource.encode()).hexdigest()[:24]
        marker = self.path / f".operation-{digest}.busy"
        try:
            handle = marker.open("x", encoding="utf-8")
        except FileExistsError:
            raise UsageError(
                f"Operation already pending. Verify remote state and {marker.name} before retrying."
            ) from None
        try:
            with handle:
                handle.write(str(os.getpid()))
            yield
        finally:
            marker.unlink(missing_ok=True)

    def active_jobs(self, node):
        return [
            job
            for job in self.jobs.list_jobs()
            if job.status in ("unknown", "running")
            and (
                job.node_id == node.node_id
                or (node.provider == "compshare" and job.provider_instance_id == node.host)
            )
        ]

    def visible(self, resources):
        return filter_visible_resources(resources, self.ws)

    def node(self, name):
        for n in self.visible(self.nodes.list_nodes()):
            if n.node_id == name:
                return _check_source(n)
        raise UsageError("No visible node with that name")

    def check_name(self, name):
        if any(n.node_id == name for n in self.nodes.list_nodes()):
            raise UsageError("Node name is already registered")

    def add(self, name, provider, target, *, user=None, port=None, workdir=None, rate=None):
        if provider in ("ssh", "slurm") and port and not user:
            raise UsageError("A custom port needs --user. SSH aliases use the port in your SSH config.")
        if provider in ("compshare", "colab") and (port or user):
            raise UsageError("Use a session or instance ID without SSH options")
        if port and port > 65535:
            raise UsageError("Invalid SSH port")
        if provider in sources.OPTIONAL:
            plugin = sources.require(provider)
            if provider == "compshare":
                plugin.validate_instance_id(target)
        if provider not in ("compshare", "colab") and target.lower().endswith(".colab.local"):
            raise UsageError("Use provider colab with the actual session name")
        node = ComputeNode(name, "colab://" + target if provider == "colab" else target)
        if provider != "ssh":
            if not self.profiles.has_provider(provider):
                if user or port:
                    raise UsageError("Source plugins do not accept SSH overrides")
                plugin = sources.require(provider)
                node.provider, node.auth_type = provider, "source:" + provider
                node.lifecycle.shutdown_command = ""
                if not callable(getattr(plugin, "run", None)):
                    raise UsageError("Source does not support command execution")
            else:
                if provider not in sources.OPTIONAL and any(
                    row["name"] == provider for row in sources.list_sources()
                ):
                    raise UsageError("Provider profile and source plugin have the same name")
                self.profiles.apply_provider_defaults(node, provider_id=provider)
        else:
            node.provider = "ssh"
        if provider == "colab":
            node.ssh_config_alias = target
            node.auth_type = "colab_cli"
        elif provider == "compshare":
            compshare_instance_id(node)
        elif user:
            node.user = user
        elif provider in ("ssh", "slurm"):
            node.ssh_config_alias, node.auth_type = target, "ssh_config"
        if port:
            node.port = port
        if workdir:
            if any(c in workdir for c in ("\n", "\r", "\x00")):
                raise UsageError("Expected a single directory")
            node.workdir = workdir
        if rate is not None:
            node.cost_policy.hourly_rate = rate
        stamp_ownership(node, self.ws)
        with interprocess_lock(self.nodes.lock_path):
            self.check_name(name)
            if provider == "compshare" and any(
                n.provider == provider and n.host == target for n in self.nodes.list_nodes()
            ):
                raise UsageError("Instance is already registered")
            return self.nodes.upsert_node(node)

    def guard(self, resource, action):
        if check_cooperative_action(resource, self.ws, action=action):
            raise UsageError("Resource is controlled by a different agent or workspace")

    def bill(self, node, count, job_id=None):
        if node.cost_policy.hourly_rate > 0:
            with interprocess_lock(self.ledger.lock_path):
                if not any(
                    s.node_id == node.node_id and s.state == "active"
                    for s in self.ledger.list_sessions(active_only=True)
                ):
                    self.ledger.start_session(node, gpu_count=count, job_id=job_id, **self.owners)

    async def cloud(self, a):
        compshare = sources.require("compshare")
        if a.action == "status":
            return await compshare.status()
        if a.action in ("instances", "zones"):
            return {a.action: await getattr(compshare, a.action)()}
        if a.action == "images":
            return {"images": await compshare.images(a.region, a.zone)}
        if a.action == "stop":
            n = self.node(a.node)
            instance = compshare_instance_id(n)
            self.guard(n, "shutdown_node")
            if self.active_jobs(n):
                raise UsageError("Resolve running or unknown jobs before stopping the instance")
            if not a.yes:
                return dict(
                    dry_run=True,
                    node_id=n.node_id,
                    instance_id=instance,
                    warning="Storage or image charges may continue after shutdown",
                )
            result = await compshare.stop(instance)
            if result.get("state") != "Stopped" or result.get("instance_id") != instance:
                raise UsageError("Shutdown not confirmed. Billing left open.")
            for session in self.ledger.list_sessions(active_only=True):
                if session.node_id == n.node_id and session.state == "active":
                    self.ledger.switch_to_stopped_storage(session.session_id)
            return dict(result, warning="Storage or image charges may continue after shutdown")
        args = (a.region, a.zone, a.gpu, a.image)
        if a.action == "capacity":
            return {"specs": await compshare.capacity(*args)}
        args += (a.count, a.cpu, a.memory_gib, a.disk_gib)
        if a.action == "quote":
            return await compshare.quote(*args)
        self.check_name(a.node)
        if not a.yes:
            quote = await compshare.quote(*args)
            return dict(
                quote,
                dry_run=True,
                node_id=a.node,
                max_price=a.max_price,
                within_limit=quote["price_cny"] <= a.max_price,
            )
        # Keep a recovery hint even if local persistence fails after purchase.
        pending = self.path / f".purchase-{a.node}.pending"
        try:
            with pending.open("x", encoding="utf-8") as marker:
                marker.write(a.node)
        except FileExistsError:
            raise UsageError(
                f"Unresolved purchase. Check CompShare inventory and {pending.name} before retrying."
            ) from None
        try:
            result = await compshare.create(*args, a.max_price)
        except compshare.PurchaseUnconfirmed:
            raise
        except compshare.CompShareError:
            # A rejected quote or price limit cannot have created an instance.
            pending.unlink()
            raise
        try:
            node = self.add(a.node, "compshare", result["instance_id"], rate=result["price_cny"])
            self.bill(node, a.count)
        except Exception:
            raise UsageError(
                "Instance created but local setup failed. Do not repeat creation. "
                "Check CompShare instance " + result["instance_id"]
            ) from None
        pending.unlink(missing_ok=True)
        return dict(result, node_id=node.node_id)

    async def run_job(self, a, argv):
        jobs = self.visible(self.jobs.list_jobs())
        if a.action == "list":
            return {"jobs": [_job(j) for j in jobs]}
        if a.action == "submit":
            n = self.node(a.node)
            if n.role != "direct":
                raise UsageError("Use slurm submit for a login node")
            command = _command(argv)
            if not a.yes:
                return dict(dry_run=True, node_id=n.node_id, gpus=a.gpus, name=a.name)
            self.guard(n, "launch_job")
            if any(not j.gpu_indices or set(j.gpu_indices).intersection(a.gpus) for j in self.active_jobs(n)):
                raise UsageError("A running or unknown job already reserves these GPUs. Refresh job status.")
            (tel,) = await probe_fleet([n], self.runner, timeout=45)
            idle = {g.index for g in tel.gpus if g.is_idle() and g.memory_total_mib > 0}
            idle.difference_update(p.gpu_index for p in tel.processes)
            if not tel.reachable or any(p.gpu_index < 0 for p in tel.processes) or not set(a.gpus) <= idle:
                raise UsageError("Requested GPUs are missing, busy or unavailable")
            try:
                job = await self.jobs.launch_job(
                    n, self.runner, command, name=a.name, workdir=a.workdir, gpu_indices=a.gpus, **self.owners
                )
            except RuntimeError:
                raise UsageError(
                    "Launch unconfirmed. Inspect job list and remote state before retrying."
                ) from None
            try:
                self.bill(n, len(a.gpus), job.job_id)
            except Exception:
                raise UsageError(
                    f"Job {job.job_id} launched. Check local billing before continuing."
                ) from None
            return _job(job)
        job = next((j for j in jobs if j.job_id == a.job), None)
        if job is None:
            raise UsageError("No visible job with that ID")
        n = self.node(job.node_id)
        if a.action == "logs":
            logs = await self.jobs.tail_logs(job.job_id, n, self.runner, lines=min(a.lines, 1000))
            return dict(job_id=job.job_id, logs=logs)
        if a.action == "status":
            if job.status in ("running", "unknown"):
                job = await self.jobs.refresh_job(job.job_id, n, self.runner)
            return _job(job)
        self.guard(job, "stop_job")
        if job.status != "running":
            raise UsageError("Only a running job may be stopped")
        if not a.yes:
            return dict(_job(job), dry_run=True)
        current = await self.jobs.refresh_job(job.job_id, n, self.runner)
        if current.status != "running":
            raise UsageError("Job is no longer confirmed running")
        return _job(await self.jobs.stop_job(job.job_id, n, self.runner))

    async def slurm(self, a, argv):
        n = self.node(a.node)
        if n.role != "slurm_login":
            raise UsageError("Expected a Slurm login node")
        client = sources.require("slurm").SlurmClient()
        if a.action == "partitions":
            return {"partitions": await client.partitions(n, self.runner)}
        if a.action == "queue":
            return {"jobs": [row.to_dict() for row in await client.queue(n, self.runner)]}
        self.guard(n, "slurm_" + a.action)
        if a.action == "cancel":
            if not a.yes:
                return dict(dry_run=True, node_id=n.node_id, slurm_id=a.job)
            result = await client.cancel(n, self.runner, str(a.job))
            if result.exit_code != 0:
                raise UsageError("Slurm cancellation failed")
            return dict(slurm_id=a.job, cancellation_requested=True)
        if not re.fullmatch(r"[0-9]+:[0-5][0-9]:[0-5][0-9]", a.time):
            raise UsageError("Expected time in HH:MM:SS")
        spec = SlurmJobSpec(
            a.name,
            _command(argv),
            partition=a.partition or "",
            gpus=a.gpus,
            time_limit=a.time,
            workdir=a.workdir or n.workdir,
        )
        if not a.yes:
            return dict(
                dry_run=True, node_id=n.node_id, gpus=a.gpus, partition=a.partition or "", time=a.time
            )
        result = await client.submit(n, self.runner, spec)
        return dict(node_id=n.node_id, slurm_id=result["slurm_id"])

    async def dispatch(self, a, argv):
        if a.group == "compshare":
            if a.action == "create" and a.yes:
                with self.operation("new:" + a.node):
                    return await self.cloud(a)
            if a.action == "stop" and a.yes:
                with self.operation("node:" + self.node(a.node).host):
                    return await self.cloud(a)
            return await self.cloud(a)
        if a.group == "providers":
            return {
                "providers": [
                    dict(provider=p.provider_id, name=p.display_name, role=p.default_role)
                    for p in self.profiles.list_providers()
                ]
            }
        if a.group == "node":
            if a.action == "list":
                return {"nodes": [_node(n) for n in self.visible(self.nodes.list_nodes())]}
            with self.operation("new:" + a.name):
                return _node(
                    self.add(
                        a.name,
                        a.provider,
                        a.target,
                        user=a.user,
                        port=a.port,
                        workdir=a.workdir,
                        rate=a.hourly_rate,
                    )
                )
        if a.group == "cost":
            totals = {}
            for session in self.visible(self.ledger.list_sessions()):
                row = self.ledger.compute_session_cost(session)
                bucket = totals.setdefault(row["currency"], dict(estimated=0.0, per_hour=0.0))
                bucket["estimated"] = round(bucket["estimated"] + row["total_cost"], 4)
                if session.ended_at is None and session.state in ("active", "stopped_storage"):
                    bucket["per_hour"] += row["burn_rate_per_hour"]
            return {"currencies": totals}
        if a.group == "gpu":
            if bool(a.nodes) == a.all:
                raise UsageError("Specify node names or --all")
            nodes = (
                self.visible(self.nodes.list_nodes(role="direct"))
                if a.all
                else [self.node(name) for name in dict.fromkeys(a.nodes)]
            )
            if any(n.role != "direct" for n in nodes):
                raise UsageError("Use slurm partitions for a login node")
            ready, skipped = [], []
            for node in nodes:
                try:
                    ready.append(_check_source(node))
                except sources.SourceError:
                    if not a.all:
                        raise
                    skipped.append(dict(node_id=node.node_id, source=_source(node), reason="source_unavailable"))
            probes = await probe_fleet(ready, self.runner, timeout=45)
            return {
                "skipped": skipped,
                "nodes": [
                    dict(
                        node_id=t.node_id,
                        reachable=t.reachable,
                        gpus=[
                            dict(
                                index=g.index,
                                name=g.name,
                                used_mib=g.memory_used_mib if g.idle_metrics_known else None,
                                total_mib=g.memory_total_mib,
                                busy_pct=g.utilization_gpu_pct if g.idle_metrics_known else None,
                            )
                            for g in t.gpus
                        ],
                    )
                    for t in probes
                ]
            }
        if a.group == "job":
            if a.action == "submit" and a.yes:
                with self.operation("node:" + self.node(a.node).host):
                    return await self.run_job(a, argv)
            return await self.run_job(a, argv)
        if a.group == "slurm":
            return await self.slurm(a, argv)
        if a.group == "sync":
            n = self.node(a.node)
            if not a.yes:
                return dict(node_id=n.node_id, dry_run=True, direction=a.direction)
            self.guard(n, "sync")
            result = await sync_files(node=n, local_path=a.local, remote_path=a.remote, direction=a.direction)
            if not result.get("ok"):
                raise UsageError("File transfer failed")
            return dict(node_id=n.node_id, direction=a.direction, transferred=True)
        raise UsageError("Unknown command")


async def run(args, runner=None):
    cut = args.index("--") if "--" in args else len(args)
    a = parser().parse_args(args[:cut])
    if cut < len(args) and not (a.group in ("job", "slurm") and a.action == "submit"):
        raise UsageError("Only submit accepts arguments after --")
    if a.group == "source":
        if a.action == "list":
            return {"sources": sources.list_sources()}
        if a.name != "ssh":
            sources.require(a.name)
        return {"name": a.name, "compatible": True, "api": 1}
    if a.group == "compshare" and a.action == "status":
        return await sources.require("compshare").status()
    return await Fleet(a, runner).dispatch(a, args[cut + 1 :])


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    compact = "--json" in args[: args.index("--") if "--" in args else len(args)]
    try:
        payload = {"ok": True, "data": asyncio.run(run(args))}
        print(json.dumps(payload, indent=None if compact else 2, ensure_ascii=True, allow_nan=False))
        return 0
    except (UsageError, sources.SourceError) as exc:
        message = str(exc)
    except KeyboardInterrupt:
        message = "Interrupted. Check remote state before resubmitting."
    except Exception:
        # SSH and provider exceptions can include login information or user commands.
        message = "Operation failed. Check the node, configuration and remote status before retrying."
    print(
        json.dumps(dict(ok=False, error=message)) if compact else message,
        file=sys.stdout if compact else sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
