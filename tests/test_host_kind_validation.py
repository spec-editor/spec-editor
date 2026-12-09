"""REQ-086: kernel declares ``host`` with required ``kind``; validation enforces it."""

from src.config._data_path import data_path
from src.config.methodology import load_methodology
from src.mcp.validator import validate
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import verifies

_KERNEL = data_path("methodologies/_kernel.yaml")


def _host(kind):
    attrs = {} if kind is None else {"kind": kind}
    return Element(
        id="HOST-001",
        aspect="implementation",
        element_type="host",
        title="h",
        status=ElementStatus.DRAFT,
        attributes=attrs,
    )


def test_kernel_declares_host_without_environment_or_deployment():
    m = load_methodology(data_path("methodologies/_kernel.yaml"))
    impl = next(a for a in m.aspects if a.name == "implementation")
    names = {et.name for et in impl.element_types}
    assert "host" in names
    assert not names & {"environment", "deployment"}
    kind = next(
        a
        for et in impl.element_types
        if et.name == "host"
        for a in et.attributes
        if a.name == "kind"
    )
    assert kind.required and kind.values == ["dev", "test", "prod"]


def test_host_kind_missing_or_other_rejected(tmp_path):
    m = load_methodology(data_path("methodologies/_kernel.yaml"))

    def run(kind, sub):
        project = tmp_path / sub
        project.mkdir()
        (project / "methodology.yaml").write_text(
            _KERNEL.read_text(encoding="utf-8"), encoding="utf-8"
        )
        storage = FilesystemStorage(project)
        storage.write_element(_host(kind))
        return validate(storage, m, fix=False)

    for i, bad in enumerate((None, "staging")):
        report = run(bad, f"bad{i}")
        assert any("attribute_required" in e.message for e in report.errors)
    report = run("prod", "ok")
    assert not [e for e in report.errors if "attribute_required" in e.message], (
        report.errors
    )


@verifies("REQ-119")
def test_host_accepts_remote_stand_attributes(tmp_path):
    """"""
    m = load_methodology(_KERNEL)
    (tmp_path / "methodology.yaml").write_text(
        _KERNEL.read_text(encoding="utf-8"), encoding="utf-8"
    )
    storage = FilesystemStorage(tmp_path)
    h = _host("test")
    h.attributes.update(
        address="u@h",
        checkout_path="/srv/x",
        sync="rsync",
        runner_roles=["devops", "tester"],
        capacity="4cpu",
        secret_ref="key",
    )
    storage.write_element(h)
    report = validate(storage, m, fix=False)
    assert not [e for e in report.errors if "HOST-001" in str(e)], report.errors


@verifies("COM-1339.check_host_placeholder")
def test_host_placeholder_example_com_and_empty_secret_ref(tmp_path):
    """"""
    m = load_methodology(_KERNEL)
    (tmp_path / "methodology.yaml").write_text(
        _KERNEL.read_text(encoding="utf-8"), encoding="utf-8"
    )
    storage = FilesystemStorage(tmp_path)
    cases = {
        "HOST-001": {},
        "HOST-002": {"address": "u@stand.example.com", "secret_ref": "k"},
        "HOST-003": {"address": "u@real.net"},
        "HOST-004": {
            "address": "u@real.net",
            "secret_ref": "k",
            "runner_roles": ["devops", "tester"],
        },
    }
    for eid, extra in cases.items():
        h = _host("test")
        h.id = eid
        h.title = f"host {eid}"
        h.attributes.update(extra)
        storage.write_element(h)
    report = validate(storage, m, fix=False)
    flagged = {w.element_id for w in report.warnings if "host_placeholder" in w.message}
    assert flagged == {"HOST-002", "HOST-003"}
    msgs = {
        w.element_id: w.message
        for w in report.warnings
        if "host_placeholder" in w.message
    }
    assert "HOST-002" in msgs["HOST-002"] and "example.com" in msgs["HOST-002"]
    assert "HOST-003" in msgs["HOST-003"] and "secret_ref" in msgs["HOST-003"]


@verifies("COM-1339")
def test_host_local_and_real_address_no_placeholder_warning(tmp_path):
    """"""
    m = load_methodology(_KERNEL)
    (tmp_path / "methodology.yaml").write_text(
        _KERNEL.read_text(encoding="utf-8"), encoding="utf-8"
    )
    storage = FilesystemStorage(tmp_path)
    local = _host("test")
    local.id = "HOST-local"
    local.title = "local stand"
    real = _host("test")
    real.id = "HOST-005"
    real.title = "real"
    real.attributes.update(address="u@real.net", secret_ref="k")
    storage.write_element(local)
    storage.write_element(real)
    report = validate(storage, m, fix=False)
    assert not [w for w in report.warnings if "host_placeholder" in w.message]


@verifies("COM-1339")
def test_host_placeholder_example_com(tmp_path):
    """"""
    _placeholder_flagged(
        tmp_path, {"address": "u@stand.example.com", "secret_ref": "k"}, "example.com"
    )


@verifies("COM-1339")
def test_host_placeholder_empty_secret_ref(tmp_path):
    """"""
    _placeholder_flagged(tmp_path, {"address": "u@real.net"}, "secret_ref")


def _placeholder_flagged(tmp_path, extra, needle):
    m = load_methodology(_KERNEL)
    (tmp_path / "methodology.yaml").write_text(
        _KERNEL.read_text(encoding="utf-8"), encoding="utf-8"
    )
    storage = FilesystemStorage(tmp_path)
    h = _host("test")
    h.attributes.update(extra)
    storage.write_element(h)
    report = validate(storage, m, fix=False)
    msgs = [w.message for w in report.warnings if "host_placeholder" in w.message]
    assert len(msgs) == 1 and "HOST-001" in msgs[0] and needle in msgs[0]


@verifies("REQ-145")
def test_installation_host_machine_facts_declared_and_validated():
    """"""
    from src.agents.tools import _installation_facts_error

    m = load_methodology(_KERNEL)
    impl = next(a for a in m.aspects if a.name == "implementation")
    host = next(et for et in impl.element_types if et.name == "host")
    names = {a.name for a in host.attributes}
    assert {
        "queue_url",
        "port_range",
        "stand_ports",
        "state_dir",
        "build_store",
        "memory_limit",
        "engine_revision",
    } <= names
    assert (
        _installation_facts_error(
            {"port_range": [9000, 9100], "stand_ports": {"dev": 9001}}
        )
        is None
    )
    assert _installation_facts_error({"port_range": [9100, 9000]})
    assert _installation_facts_error({"state_dir": " "})
    assert _installation_facts_error({"stand_ports": [1]})
