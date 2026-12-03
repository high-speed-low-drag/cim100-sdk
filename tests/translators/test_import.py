import importlib


def test_translators_import_without_solvers():
    mod = importlib.import_module("cim100.translators")
    assert issubclass(mod.Unsupported, Exception)
