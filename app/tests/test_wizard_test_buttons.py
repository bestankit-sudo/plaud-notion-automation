import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKER_STATE_DIR", str(tmp_path / "state"))
    from app.server import app
    return TestClient(app)


def test_wizard_html_has_test_buttons(client):
    html = client.get("/static/wizard.html").text
    assert html.count('class="test-btn"') >= 3  # provider key, HF, Notion


def test_wizard_js_calls_test_endpoints(client):
    js = client.get("/static/wizard.js").text
    assert "/api/setup/test/" in js


def test_wizard_offers_deepinfra_transcription(client):
    html = client.get("/static/wizard.html").text
    assert 'name="transcription_provider" value="local" checked' in html
    assert 'name="transcription_provider" value="deepinfra"' in html
    assert 'name="DEEPINFRA_API_KEY"' in html
    assert 'data-test="deepinfra"' in html and 'data-status="deepinfra"' in html


def test_wizard_js_sends_transcription_choice_and_key(client):
    js = client.get("/static/wizard.js").text
    assert "transcription_provider: transcription" in js
    assert 'secrets["DEEPINFRA_API_KEY"]' in js
    assert 'endpoint = "deepinfra"' in js
