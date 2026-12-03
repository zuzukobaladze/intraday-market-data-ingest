import pytest


@pytest.fixture(autouse=True)
def _no_instance_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    # With no AWS credentials (a CI runner; a laptop without ~/.aws) botocore asks the
    # cloud metadata address when a client is created. No test may depend on that.
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
