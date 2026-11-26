pytest_plugins = ["pytester"]


def test_plugin_generates_markdown_report(pytester):
    pytester.makepyfile(
        """
        import pytest

        @pytest.mark.parametrize("port", [50001, 50002, 50003])
        def test_rpc_timeout(port):
            raise TimeoutError(f"RPC call to simulator:{port} timed out after 3000ms")

        def test_contract_key_error():
            payload = {"status": "OK"}
            _ = payload["chamber_state"]
        """
    )

    report_file = pytester.path / "out.md"
    result = pytester.runpytest("--triage", "--triage-mode=rule", f"--triage-out={report_file}")
    result.assert_outcomes(failed=4)
    assert report_file.exists()

    content = report_file.read_text(encoding="utf-8")
    assert "聚类收敛为 **`2` 个根因簇**" in content
    assert "env_timeout" in content
    assert "contract_mismatch" in content
