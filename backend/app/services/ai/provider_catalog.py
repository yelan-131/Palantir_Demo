"""Read the model directory from an explicitly selected provider service."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import BaseModel, Field, SecretStr

from app.core.production_errors import coded_error

from .model_catalog import catalog_from_legacy, official_deepseek_model
from .providers import EXTERNAL_PROVIDERS
from .settings import DEEPSEEK_CONTEXT_WINDOW, DEEPSEEK_MAX_OUTPUT_TOKENS


MASKED_API_KEY = '********'
MAX_CATALOG_BYTES = 2 * 1024 * 1024
REASONING_EFFORTS = {'minimal', 'low', 'medium', 'high', 'xhigh', 'max'}
CATALOG_ERROR = 'AI_MODEL_CATALOG_QUERY_FAILED'


class ProviderCatalogService(BaseModel):
    id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,64}$')
    provider: str = 'openai-compatible'
    baseUrl: str = Field(max_length=2048)
    apiKey: SecretStr | None = Field(default=None, max_length=4096)
    organization: str | None = Field(default=None, max_length=512)
    project: str | None = Field(default=None, max_length=512)
    timeoutSeconds: int | None = Field(default=None, ge=1, le=300)


def _models_url(service: ProviderCatalogService) -> str:
    if service.provider not in EXTERNAL_PROVIDERS:
        raise ValueError('该接口适配类型不支持查询模型目录')
    base_url = service.baseUrl.strip()
    try:
        url = urlsplit(base_url)
        valid = (
            url.scheme in {'http', 'https'} and url.hostname and url.username is None
            and url.password is None and not url.fragment and '\\' not in base_url
            and not any(ord(char) < 33 or ord(char) == 127 for char in base_url)
            and (url.port is None or url.port > 0)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError('请填写不含账号密码或片段的 HTTP(S) 服务地址')

    path = url.path.rstrip('/').removesuffix('/chat/completions')
    if not path.endswith('/models'):
        path += '/models'
    return urlunsplit((url.scheme, url.netloc, path, url.query, ''))


def _api_key(service: ProviderCatalogService, settings: dict[str, Any]) -> str:
    key = service.apiKey.get_secret_value().strip() if service.apiKey else ''
    if key != MASKED_API_KEY:
        return key

    services = settings.get('modelServices')
    if services is None:
        services, _ = catalog_from_legacy(settings)
    stored = next((item for item in services if item['id'] == service.id), None)
    if (
        not stored or stored.get('baseUrl') != service.baseUrl
        or (stored.get('provider') or 'openai-compatible') != service.provider
        or not stored.get('apiKey') or stored['apiKey'] == MASKED_API_KEY
    ):
        raise ValueError('当前连接配置无法使用已保存的密钥，请重新填写 API Key')
    return stored['apiKey']


def _model_entries(payload: object, base_url: str, api_key: str) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or not isinstance(payload.get('data'), list):
        raise coded_error(502, CATALOG_ERROR, '供应商未返回有效的模型目录')

    models: dict[str, dict[str, Any]] = {}
    for item in payload['data']:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str):
            continue
        model_id = item['id'].strip()
        if not model_id or model_id in models or (api_key and api_key in model_id):
            continue
        name = item.get('name') or item.get('display_name')
        if not isinstance(name, str) or not name.strip() or (api_key and api_key in name):
            name = model_id
        modalities = item.get('input_modalities', item.get('inputTypes'))
        inputs = ['text']
        if isinstance(modalities, list) and modalities:
            inputs = [kind for kind in ('text', 'image') if kind in modalities]
            if not inputs:
                continue
        model = {'id': model_id, 'name': name.strip(), 'inputTypes': inputs}

        official = official_deepseek_model(base_url, model_id)
        window_limit = DEEPSEEK_CONTEXT_WINDOW if official else 2_000_000
        output_limit = DEEPSEEK_MAX_OUTPUT_TOKENS if official else 32768
        window = item.get('context_window', item.get('contextWindow'))
        output = item.get('max_output_tokens', item.get('maxTokens'))
        if type(window) is int and 1000 <= window <= window_limit:
            model['contextWindow'] = window
        if type(output) is int and 32 <= output <= output_limit and output < model.get('contextWindow', window_limit + 1):
            model['maxTokens'] = output
        effort = item.get('effort')
        default_effort = effort.get('default_level') if isinstance(effort, dict) else item.get('reasoningEffort')
        if isinstance(default_effort, str) and default_effort in REASONING_EFFORTS:
            model['reasoningEffort'] = default_effort
        models[model_id] = model
    if payload['data'] and not models:
        raise coded_error(502, CATALOG_ERROR, '供应商未返回可添加的模型')
    return list(models.values())


async def fetch_provider_models(service: ProviderCatalogService, settings: dict[str, Any]) -> list[dict[str, Any]]:
    url = _models_url(service)
    key = _api_key(service, settings)
    headers = {'Accept': 'application/json'}
    if key:
        header, value = ('api-key', key) if service.provider == 'azure-openai' else ('Authorization', f'Bearer {key}')
        headers[header] = value
    if service.organization:
        headers['OpenAI-Organization'] = service.organization.strip()
    if service.project:
        headers['OpenAI-Project'] = service.project.strip()
    if any(not value.isascii() or any(ord(char) < 32 or ord(char) == 127 for char in value) for value in headers.values()):
        raise ValueError('API Key、Organization 和 Project 不能包含非 ASCII 或控制字符')

    timeout = min(service.timeoutSeconds or 15, 30)
    try:
        async with asyncio.timeout(timeout), httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            async with client.stream('GET', url, headers=headers) as response:
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > MAX_CATALOG_BYTES:
                        raise coded_error(502, CATALOG_ERROR, '供应商返回的模型目录超出读取上限')
                    data.extend(chunk)
        payload = json.loads(data)
    except httpx.InvalidURL:
        raise ValueError('服务地址格式不正确') from None
    except (TimeoutError, httpx.TimeoutException):
        raise coded_error(504, CATALOG_ERROR, '查询供应商模型目录超时') from None
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        message = {
            401: '供应商未接受 API Key，请核对密钥',
            403: '供应商未授权读取模型目录，请核对密钥权限',
            404: '供应商未提供模型列表，请核对服务地址或手动添加模型',
            405: '供应商未提供模型列表，请核对服务地址或手动添加模型',
            429: '供应商限制了查询频率，请稍后重试',
        }.get(status, f'供应商模型目录查询失败（HTTP {status}）')
        raise coded_error(502, CATALOG_ERROR, message) from None
    except httpx.RequestError:
        raise coded_error(502, CATALOG_ERROR, '后端无法连接供应商模型目录') from None
    except (UnicodeError, ValueError, RecursionError):
        raise coded_error(502, CATALOG_ERROR, '供应商未返回有效的模型目录') from None
    return _model_entries(payload, service.baseUrl, key)
