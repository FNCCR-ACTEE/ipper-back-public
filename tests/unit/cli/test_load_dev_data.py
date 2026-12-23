"""Tests for the load_dev_data CLI command."""

from click.testing import CliRunner

from app.cli.load_dev_data import load_dev_data


class TestLoadDevDataCommand:
    """Tests for the load_dev_data command."""

    def test_load_dev_data_requires_force_flag(self):
        """Test that load_dev_data command requires --force flag (or confirmation)."""
        runner = CliRunner()
        result = runner.invoke(load_dev_data, [])

        # Without --force, the command should abort due to click.confirm()
        assert result.exit_code == 1
        assert "Aborted!" in result.output

    def test_load_dev_data_accepts_force_flag(self):
        """Test that load_dev_data command accepts --force flag."""
        runner = CliRunner()
        # The command will fail at database connection, but should pass the confirmation
        result = runner.invoke(load_dev_data, ["--force"])

        # Should not fail with "Aborted!" since we used --force
        assert "Aborted!" not in result.output
