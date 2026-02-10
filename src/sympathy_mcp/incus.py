"""Incus CLI wrapper functions.

All VM operations shell out to the `incus` CLI and return structured results.
Uses asyncio.create_subprocess_exec for non-blocking execution.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

@dataclass
class ExecResult:
    """Result of running a command inside a VM."""
    stdout: str
    stderr: str
    exit_code: int


@dataclass
class VMInfo:
    """Status information for a single VM/container."""
    name: str
    status: str  # Running, Stopped, etc.
    type: str    # container or virtual-machine
    ipv4: str = ""
    ipv6: str = ""
    architecture: str = ""
    pid: int = 0
    processes: int = 0
    memory_usage: int = 0
    cpu_usage: int = 0
    snapshots: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

# Incus instance names: alphanumeric, hyphens allowed, no leading hyphen
_VALID_NAME = re.compile(r"^[a-zA-Z][a-zA-Z0-9\-]*$")


def _validate_vm_name(name: str) -> None:
    """Validate that a VM/container name is safe."""
    if not name or not name.strip():
        raise ValueError("VM name cannot be empty")
    if not _VALID_NAME.match(name):
        raise ValueError(
            f"Invalid VM name '{name}': must start with a letter, "
            "contain only alphanumeric characters and hyphens"
        )


def _validate_path(path: str) -> None:
    """Validate a file path inside a VM (basic safety checks)."""
    if not path or not path.strip():
        raise ValueError("Path cannot be empty")
    if "\x00" in path:
        raise ValueError("Path cannot contain null bytes")
    # Normalize and check for traversal — we allow absolute paths only
    if not path.startswith("/"):
        raise ValueError(f"Path must be absolute (start with /): '{path}'")


def _validate_local_path(path: str) -> None:
    """Validate a local file path on the host."""
    if not path or not path.strip():
        raise ValueError("Local path cannot be empty")
    if "\x00" in path:
        raise ValueError("Path cannot contain null bytes")


def _validate_snapshot_name(name: str) -> None:
    """Validate a snapshot name."""
    if not name or not name.strip():
        raise ValueError("Snapshot name cannot be empty")
    if not re.match(r"^[a-zA-Z0-9_\-]+$", name):
        raise ValueError(
            f"Invalid snapshot name '{name}': "
            "only alphanumeric, hyphens, and underscores allowed"
        )


# ---------------------------------------------------------------------------
# Core CLI runner
# ---------------------------------------------------------------------------

async def _run_incus(
    *args: str,
    timeout: int = 120,
    stdin_data: bytes | None = None,
) -> ExecResult:
    """Run an incus CLI command and capture output.

    Args:
        *args: Arguments to pass to `incus` (e.g., "exec", "hello-test", "--", "ls")
        timeout: Maximum seconds to wait for the command.
        stdin_data: Optional bytes to pipe to stdin.

    Returns:
        ExecResult with stdout, stderr, and exit code.

    Raises:
        TimeoutError: If the command exceeds the timeout.
        OSError: If the incus binary is not found.
    """
    proc = await asyncio.create_subprocess_exec(
        "incus", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE if stdin_data else asyncio.subprocess.DEVNULL,
    )

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(input=stdin_data),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise TimeoutError(
            f"incus command timed out after {timeout}s: incus {' '.join(args)}"
        )

    return ExecResult(
        stdout=stdout_bytes.decode("utf-8", errors="replace"),
        stderr=stderr_bytes.decode("utf-8", errors="replace"),
        exit_code=proc.returncode or 0,
    )


# ---------------------------------------------------------------------------
# VM operations
# ---------------------------------------------------------------------------

async def vm_exec(
    vm: str,
    command: str,
    workdir: str = "/",
    timeout: int = 120,
) -> ExecResult:
    """Execute a command inside a VM/container.

    Uses `incus exec <vm> --cwd <workdir> -- sh -c <command>` to run
    the command in a shell so pipes, redirects, etc. work.
    """
    _validate_vm_name(vm)
    if not command or not command.strip():
        raise ValueError("Command cannot be empty")

    return await _run_incus(
        "exec", vm,
        "--cwd", workdir,
        "--", "sh", "-c", command,
        timeout=timeout,
    )


async def vm_file_read(vm: str, path: str) -> str:
    """Read a file from inside a VM/container.

    Uses `incus exec <vm> -- cat <path>` for simplicity and reliability.
    """
    _validate_vm_name(vm)
    _validate_path(path)

    result = await _run_incus("exec", vm, "--", "cat", path)
    if result.exit_code != 0:
        raise RuntimeError(
            f"Failed to read {path} from {vm}: {result.stderr.strip()}"
        )
    return result.stdout


async def vm_file_write(vm: str, path: str, content: str) -> ExecResult:
    """Write content to a file inside a VM/container.

    Uses a temp file on the host + `incus file push` to handle large content
    safely (no shell escaping issues).
    """
    _validate_vm_name(vm)
    _validate_path(path)

    # Write content to a temp file on the host
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".tmp", delete=False
    ) as tmp:
        tmp.write(content)
        tmp_path = tmp.name

    try:
        # Push the temp file into the VM
        result = await _run_incus(
            "file", "push", tmp_path, f"{vm}{path}",
        )
        return result
    finally:
        # Clean up the temp file
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


async def vm_file_push(
    vm: str,
    local_path: str,
    remote_path: str,
) -> ExecResult:
    """Push a file from the host into a VM/container.

    Uses `incus file push <local> <vm><remote>`.
    """
    _validate_vm_name(vm)
    _validate_local_path(local_path)
    _validate_path(remote_path)

    # Verify local file exists
    if not Path(local_path).is_file():
        raise FileNotFoundError(f"Local file not found: {local_path}")

    return await _run_incus(
        "file", "push", local_path, f"{vm}{remote_path}",
    )


async def vm_file_pull(
    vm: str,
    remote_path: str,
    local_path: str,
) -> ExecResult:
    """Pull a file from a VM/container to the host.

    Uses `incus file pull <vm><remote> <local>`.
    """
    _validate_vm_name(vm)
    _validate_path(remote_path)
    _validate_local_path(local_path)

    # Ensure local directory exists
    local_dir = Path(local_path).parent
    local_dir.mkdir(parents=True, exist_ok=True)

    return await _run_incus(
        "file", "pull", f"{vm}{remote_path}", local_path,
    )


async def vm_snapshot(vm: str, name: str) -> ExecResult:
    """Create a snapshot of a VM/container.

    Uses `incus snapshot create <vm> <name>`.
    """
    _validate_vm_name(vm)
    _validate_snapshot_name(name)

    return await _run_incus("snapshot", "create", vm, name)


async def vm_restore(vm: str, snapshot: str) -> ExecResult:
    """Restore a VM/container to a named snapshot.

    Uses `incus snapshot restore <vm> <snapshot>`.
    """
    _validate_vm_name(vm)
    _validate_snapshot_name(snapshot)

    return await _run_incus("snapshot", "restore", vm, snapshot)


async def vm_status(vm: str) -> VMInfo:
    """Get detailed status of a VM/container.

    Uses `incus list <vm> --format json` for structured data.
    """
    _validate_vm_name(vm)

    result = await _run_incus("list", vm, "--format", "json")
    if result.exit_code != 0:
        raise RuntimeError(
            f"Failed to get status for {vm}: {result.stderr.strip()}"
        )

    try:
        instances = json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Failed to parse incus output: {e}")

    if not instances:
        raise RuntimeError(f"VM/container '{vm}' not found")

    # Find exact match (incus list does prefix matching)
    instance = None
    for inst in instances:
        if inst.get("name") == vm:
            instance = inst
            break

    if instance is None:
        raise RuntimeError(f"VM/container '{vm}' not found")

    # Extract network info
    ipv4 = ""
    ipv6 = ""
    state = instance.get("state", {})
    networks = state.get("network", {})
    for iface_name, iface in networks.items():
        if iface_name == "lo":
            continue
        for addr in iface.get("addresses", []):
            if addr.get("family") == "inet" and addr.get("scope") == "global":
                ipv4 = ipv4 or addr.get("address", "")
            elif addr.get("family") == "inet6" and addr.get("scope") == "global":
                ipv6 = ipv6 or addr.get("address", "")

    # Extract snapshots
    snapshot_names = []
    for snap in instance.get("snapshots", []) or []:
        if isinstance(snap, dict):
            snapshot_names.append(snap.get("name", ""))
        elif isinstance(snap, str):
            snapshot_names.append(snap)

    return VMInfo(
        name=instance.get("name", vm),
        status=instance.get("status", "Unknown"),
        type=instance.get("type", "unknown"),
        architecture=instance.get("architecture", ""),
        ipv4=ipv4,
        ipv6=ipv6,
        pid=state.get("pid", 0),
        processes=state.get("processes", 0),
        memory_usage=state.get("memory", {}).get("usage", 0),
        cpu_usage=state.get("cpu", {}).get("usage", 0),
        snapshots=snapshot_names,
    )


async def vm_list() -> list[VMInfo]:
    """List all VMs/containers with status.

    Uses `incus list --format json`.
    """
    result = await _run_incus("list", "--format", "json")
    if result.exit_code != 0:
        raise RuntimeError(
            f"Failed to list VMs: {result.stderr.strip()}"
        )

    try:
        instances = json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Failed to parse incus output: {e}")

    vms: list[VMInfo] = []
    for inst in instances:
        # Extract first global IPv4
        ipv4 = ""
        state = inst.get("state", {})
        networks = state.get("network", {})
        for iface_name, iface in networks.items():
            if iface_name == "lo":
                continue
            for addr in iface.get("addresses", []):
                if addr.get("family") == "inet" and addr.get("scope") == "global":
                    ipv4 = ipv4 or addr.get("address", "")

        vms.append(VMInfo(
            name=inst.get("name", ""),
            status=inst.get("status", "Unknown"),
            type=inst.get("type", "unknown"),
            ipv4=ipv4,
        ))

    return vms
