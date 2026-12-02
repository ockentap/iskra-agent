"""Tests for the /version slash command."""

from unittest.mock import patch

from cli import IskraCLI






def test_process_command_version_prints_version_info():
    cli_obj = IskraCLI.__new__(IskraCLI)

    with patch("iskra_cli.main._print_version_info") as mock_print:
        assert cli_obj.process_command("/version") is True

    mock_print.assert_called_once_with(check_updates=True)
