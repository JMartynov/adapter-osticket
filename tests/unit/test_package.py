"""T-02 smoke test: the plugin package imports and declares a version."""

import saf_adapter_osticket


def test_package_imports() -> None:
    assert saf_adapter_osticket.__version__ == "0.1.0"
