def test_packages_import():
    import orchestrator
    import sre_lab

    assert orchestrator.__name__ == "orchestrator"
    assert sre_lab.__name__ == "sre_lab"
