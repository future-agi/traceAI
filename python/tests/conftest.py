"""Pytest configuration and common fixtures for fi_instrumentation tests."""

import os
import pytest
from typing import Dict, Any, Generator
from unittest.mock import patch, MagicMock

@pytest.fixture(autouse=True)
def _collector_at_a_closed_local_port(monkeypatch):
    """Point the collector URLs at a closed local port for every test.

    A test that calls register() exports spans at shutdown; with the URLs unset that goes to
    api.futureagi.com. A test that needs them absent (a default-endpoint test) removes them
    itself with monkeypatch.delenv.
    """
    monkeypatch.setenv("FI_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("FI_GRPC_URL", "http://127.0.0.1:9")
    # FI_TRACES_URL takes precedence over FI_BASE_URL; one set in the shell would send spans
    # elsewhere and change what tests resolve. A test that needs it sets it itself.
    monkeypatch.delenv("FI_TRACES_URL", raising=False)


@pytest.fixture
def clean_env():
    """Fixture to clean environment variables before each test."""
    # Store original env vars
    original_env = dict(os.environ)
    
    # Clear relevant environment variables
    env_vars_to_clear = [
        "FI_PROJECT_NAME",
        "FI_PROJECT_VERSION_NAME",
        "FI_API_KEY",
        "FI_SECRET_KEY",
        "FI_HIDE_LLM_INVOCATION_PARAMETERS",
        "FI_HIDE_INPUTS",
        "FI_HIDE_OUTPUTS",
        "FI_HIDE_INPUT_MESSAGES",
        "FI_HIDE_OUTPUT_MESSAGES",
        "FI_HIDE_INPUT_IMAGES",
        "FI_HIDE_INPUT_TEXT",
        "FI_HIDE_OUTPUT_TEXT",
        "FI_HIDE_EMBEDDING_VECTORS",
        "FI_BASE64_IMAGE_MAX_LENGTH",
        "FI_HIDE_ERROR_DETAILS",
        "FI_PII_REDACTION",
    ]
    
    for var in env_vars_to_clear:
        os.environ.pop(var, None)

    # FI_BASE_URL, FI_GRPC_URL and FI_TRACES_URL are left alone: the autouse fixture
    # _collector_at_a_closed_local_port sets or clears them for every test.

    yield
    
    # Restore original environment
    os.environ.clear()
    os.environ.update(original_env)


@pytest.fixture
def mock_requests():
    """Mock requests module for HTTP calls."""
    with patch('requests.post') as mock_post, \
         patch('requests.Session.post', new=mock_post), \
         patch('requests.get') as mock_get:
        mock_response = MagicMock()
        mock_response.json.return_value = {"result": {"isUserEvalTemplate": False, "evalTemplate": {}}}
        mock_response.raise_for_status.return_value = None
        mock_response.status_code = 200
        mock_post.return_value = mock_response
        mock_get.return_value = mock_response
        yield {
            'post': mock_post,
            'get': mock_get,
            'response': mock_response
        }


@pytest.fixture
def sample_env_vars():
    """Sample environment variables for testing."""
    return {
        "FI_BASE_URL": "https://test-api.example.com",
        "FI_GRPC_URL": "https://test-grpc.example.com:50051",
        "FI_PROJECT_NAME": "test_project",
        "FI_PROJECT_VERSION_NAME": "test_version",
        "FI_API_KEY": "test_api_key",
        "FI_SECRET_KEY": "test_secret_key",
    }


@pytest.fixture
def set_env_vars(sample_env_vars):
    """Set environment variables for testing."""
    for key, value in sample_env_vars.items():
        os.environ[key] = value
    yield sample_env_vars
    # Cleanup handled by clean_env fixture


@pytest.fixture(autouse=True)
def mock_eval_config_check():
    """Auto-mock eval config checks to avoid HTTP calls."""
    with patch('fi_instrumentation.otel.check_custom_eval_config_exists') as mock_check, \
         patch('fi_instrumentation.fi_types.get_custom_eval_template') as mock_fi_types_template, \
         patch('fi_instrumentation.settings.get_custom_eval_template') as mock_template:
        mock_fi_types_template.return_value = {"isUserEvalTemplate": False, "evalTemplate": {}}
        mock_check.return_value = False
        mock_template.return_value = {"isUserEvalTemplate": False, "evalTemplate": {}}
        yield {
            'check': mock_check,
            'template': mock_template
        }


@pytest.fixture(autouse=True)
def mock_all_http_requests():
    """Mock all HTTP requests to prevent network calls during tests."""
    import requests
    
    with patch.object(requests, 'post') as mock_post, \
         patch.object(requests, 'get') as mock_get, \
         patch.object(requests, 'put') as mock_put, \
         patch.object(requests, 'delete') as mock_delete:
        
        # Configure all HTTP method mocks
        mock_response = MagicMock()
        mock_response.json.return_value = {"result": {"isUserEvalTemplate": False, "evalTemplate": {}}}
        mock_response.raise_for_status.return_value = None
        mock_response.status_code = 200
        mock_response.text = '{"result": {"isUserEvalTemplate": false}}'
        
        mock_post.return_value = mock_response
        mock_get.return_value = mock_response
        mock_put.return_value = mock_response
        mock_delete.return_value = mock_response
        
        yield {
            'post': mock_post,
            'get': mock_get,
            'put': mock_put,
            'delete': mock_delete,
            'response': mock_response
        } 