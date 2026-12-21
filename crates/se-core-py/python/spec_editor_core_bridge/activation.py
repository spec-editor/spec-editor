"""Read-only activation preflight. A working tree never grants live access.

Copied captures need a generated test identity. A live grant requires an explicit
call from the owning pinned CONTROL or EXECUTION loop process and its receiving-build receipt.
No Source configuration loader, migration, directory creation or emit runs here.
"""
import hashlib
import json
import os
import pwd
import sys
from pathlib import Path

_COPY_ID = 'native-core-parity-isolated-copy'
_GRANTS = {}


def _refuse(reason):
    raise RuntimeError('native-core activation refused: ' + reason)


def _json(path):
    try:
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            raise ValueError('expected an object')
        return value
    except (OSError, ValueError) as exc:
        _refuse(f'cannot validate {path.name}: {exc}')


def _identity(root):
    # load_project_identity() can write a missing id, so it must not be used here.
    try:
        import yaml
    except ImportError:
        _refuse('PyYAML is required to read project.yaml; install the spec-editor-core wheel with its declared dependencies (PyYAML>=6.0,<7)')
    try:
        value = yaml.safe_load((root / 'project.yaml').read_text())
    except (OSError, ValueError, yaml.YAMLError) as exc:
        _refuse(f'cannot read existing project identity: {exc}')
    if not isinstance(value, dict) or not value.get('key') or not value.get('id'):
        _refuse('an existing project key and persistent id are required')
    return value


def _copy(root, identity):
    marker = root / '.native-core-copy.json'
    if not marker.exists():
        return False
    manifest = _json(marker)
    if identity['id'] != _COPY_ID:
        _refuse('capture marker requires the generated isolated project identity')
    if marker.is_symlink() or (root / 'project.yaml').is_symlink():
        _refuse('capture identity and marker must not be symlinks')
    original = manifest.get('source')
    if original:
        source = Path(original).resolve()
        if root == source or root.is_relative_to(source):
            _refuse('a capture marker cannot authorize its original source project')
    from .paths import runtime_dir

    rt = runtime_dir(root)
    for directory in (rt, rt / "tracestorage"):
        if directory.is_symlink():
            _refuse("writable capture runtime must not be a symlink")
    native = rt / "tracestorage"
    if native.exists():
        for path in native.rglob('*'):
            if path.is_symlink() or (path.is_file() and path.stat().st_nlink > 1):
                _refuse('writable capture files must not be symlinks or hard links')
    return True


def installation_project():
    tracing = sys.modules.get('src.tracing')
    bound = getattr(tracing, '_process_project', None)
    selected = os.environ.get('SPEC_EDITOR_PROJECT') or os.environ.get('SE_CORE_COPY')
    if bound and selected and Path(bound).resolve() != Path(selected).resolve():
        _refuse('bound process project and selected project differ')
    return Path(bound or selected or Path.cwd()).resolve()


def require_drained_legacy_spill(project_path):
    """Switch only after Source has drained its old durable spill files.

    The native store has no legacy spill consumer. Refuse before installation
    rather than silently leaving accepted old records behind. Inspect metadata
    only; do not replay/delete files or reproduce Source's ownership policy.
    """
    from .paths import runtime_dir

    directory = runtime_dir(project_path) / "journal_spill"
    if directory.is_symlink():
        raise RuntimeError('Legacy journal spill must be drained by the original Source writer before activation')
    if directory.exists():
        for path in directory.iterdir():
            if path.is_symlink() or not path.is_file() or path.stat().st_size:
                raise RuntimeError('Legacy journal spill must be drained by the original Source writer before activation')


def require_access(project_path, *, confirm_live=False, build_receipt=None):
    """Validate before patching modules or opening the writable native handle.

    A successful live grant is local to this PID. Later lazy opens revalidate its
    receipt, identity, homes, bound process and module origins; a fork gets none.
    """
    return _access(project_path, confirm_live=confirm_live, build_receipt=build_receipt, record_grant=True)


def _access(project_path, *, confirm_live, build_receipt, record_grant):
    root = Path(project_path).resolve()
    identity = _identity(root)
    if _copy(root, identity):
        return 'isolated-copy'
    previous = _GRANTS.get((os.getpid(), str(root)))
    if not confirm_live:
        if previous is None:
            _refuse('live access needs confirm_live=True in the owning pinned CONTROL process')
        build_receipt, expected_hash = previous
    else:
        expected_hash = None
    if not build_receipt:
        _refuse('an explicit receiving-build receipt is required')
    receipt_path = Path(build_receipt).resolve()
    receipt = _json(receipt_path)
    digest = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
    if expected_hash is not None and digest != expected_hash:
        _refuse('receiving-build receipt changed after confirmation')
    if receipt.get('version') != 1 or not receipt.get('revision'):
        _refuse('unsupported receiving-build receipt')
    expected_identity = {'path': str(root), 'key': identity['key'], 'id': identity['id']}
    if receipt.get('project') != expected_identity:
        _refuse('receipt project identity differs from the live project')
    user_home = Path.home().resolve()
    account_home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    if user_home != account_home or receipt.get('user_home') != str(user_home):
        _refuse('process home differs from the owning user home')
    installation = Path(os.environ.get('SPEC_EDITOR_HOME') or user_home / '.spec-editor').resolve()
    if receipt.get('installation_home') != str(installation):
        _refuse('installation home differs from the receiving build')
    registry = _json(installation / 'projects.json')
    registered = registry.get(identity['key']) or {}
    if not isinstance(registered, dict) or not registered.get('path') or Path(registered['path']).resolve() != root:
        _refuse('installation registry does not own this project')
    build = Path(receipt.get('build_root') or '.').resolve()
    expected_root = (installation / 'builds' / identity['key']).resolve()
    if receipt_path != (build / '.native-core-build.json').resolve() or not build.is_relative_to(expected_root):
        _refuse('receipt is outside the owning installation build directory')
    if build == root or build.is_relative_to(root) or root.is_relative_to(build):
        _refuse('working-tree code cannot grant live activation')
    tracing = sys.modules.get('src.tracing')
    provider = receipt.get('control_module')
    modules = receipt.get('modules') or {}
    if not isinstance(provider,str) or not provider or provider not in modules:
        _refuse('receipt must name its pinned control ownership module')
    topology = sys.modules.get(provider)
    if tracing is None or topology is None:
        _refuse('owning CONTROL process modules are not loaded (CLI/script/test context)')
    bound = getattr(tracing, '_process_project', None)
    if not bound or Path(bound).resolve() != root or installation_project() != root:
        _refuse('process is bound to a different project')
    for name, module in (('src.tracing', tracing), (provider, topology)):
        declared = modules.get(name) or {}
        filename = getattr(module, '__file__', None)
        if not filename:
            _refuse(f'{name} has no pinned code origin')
        origin = Path(filename).resolve()
        if not origin.is_relative_to(build) or declared.get('path') != str(origin.relative_to(build)):
            _refuse(f'{name} is loaded from a working tree or another build')
        if hashlib.sha256(origin.read_bytes()).hexdigest() != declared.get('sha256'):
            _refuse(f'{name} differs from the confirmed build receipt')
    # Only execute the receiving provider after proving its code origin/hash.
    required=('current_process_loop','loop_state_dir','control_loop_holder','execution_loop_for_project')
    if any(not callable(getattr(topology,name,None)) for name in required) or not all(hasattr(getattr(topology,'Loop',None),name) for name in ('CONTROL','EXECUTION')):
        _refuse('pinned control provider lacks its ownership protocol')
    loop = topology.current_process_loop()
    if loop is None or loop not in (topology.Loop.CONTROL, topology.Loop.EXECUTION):
        _refuse('live activation is restricted to the owning CONTROL or pinned EXECUTION loop process')
    state_dir = Path(topology.loop_state_dir()).resolve()
    if receipt.get('loop_state_dir') != str(state_dir) or not state_dir.is_relative_to(installation):
        _refuse('loop state belongs to a different installation home')
    if loop == topology.Loop.CONTROL:
        holder = topology.control_loop_holder(state_dir=state_dir)
        slot = 'control-loop'
    else:
        holder = topology.execution_loop_for_project(root, state_dir=state_dir)
        slot = 'execution-loop'
    if holder is None or holder.pid != os.getpid() or holder.revision != receipt['revision']:
        _refuse(f'this pinned process does not hold the {slot} slot of the same build')
    if not holder.project or Path(holder.project).resolve() != root:
        _refuse(f'{slot} slot belongs to a different project')
    if record_grant:
        _GRANTS[(os.getpid(), str(root))] = (str(receipt_path), digest)
    return 'owning-control-build'


def live_install_allowed(project_path, *, confirm_live=False, build_receipt=None):
    """Return None if authorized, otherwise a human-readable refusal reason.

    Unlike require_access, this probe never records a live grant. Explicit
    installation still revalidates and grants in the same owning process.
    Copies use the same read-only identity checks. No application imports run.
    """
    try:
        _access(project_path, confirm_live=confirm_live, build_receipt=build_receipt, record_grant=False)
    except Exception as error:
        return str(error) or type(error).__name__
    return None
