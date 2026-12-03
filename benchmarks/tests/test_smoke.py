from cim100_benchmarks.cli import main


def test_cli_runs():
    assert main([]) == 0
