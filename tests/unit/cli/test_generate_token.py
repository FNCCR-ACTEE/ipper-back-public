"""Tests for the generate_token CLI command."""

from click.testing import CliRunner

from app.cli.generate_token import generate_token


class TestGenerateTokenCommand:
    """Tests for the generate_token command."""

    def test_generate_token_fails_when_not_e2e_environment(self, monkeypatch):
        """Test that generate_token command fails when ENVIRONMENT is not 'e2e'."""
        # Ensure ENVIRONMENT is not 'e2e'
        monkeypatch.setenv("ENVIRONMENT", "production")

        runner = CliRunner()
        result = runner.invoke(generate_token, ["--email", "e2e-test@ipper.fr"])

        assert result.exit_code == 1
        assert "ERROR" in result.output
        assert "E2E environment" in result.output

    def test_generate_token_fails_when_env_var_missing(self, monkeypatch):
        """Test that generate_token command fails when ENVIRONMENT is not set."""
        # Remove ENVIRONMENT if it exists
        monkeypatch.delenv("ENVIRONMENT", raising=False)

        runner = CliRunner()
        result = runner.invoke(generate_token, ["--email", "e2e-test@ipper.fr"])

        assert result.exit_code == 1
        assert "ERROR" in result.output
        assert "E2E environment" in result.output
