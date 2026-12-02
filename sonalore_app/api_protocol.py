"""Select the wire format for an OpenAI-compatible HTTP provider."""
from urllib.parse import urlsplit


def api_mode(provider):
    transport = provider.get('transport') or provider.get('provider_type') or 'api'
    if transport != 'api':
        raise ValueError('此通道已停用，请选择 Chat Completions 或 Responses API')
    mode = provider.get('api_mode')
    if mode in ('responses', 'chat_completions'):
        return mode
    if mode not in (None, '', 'auto'):
        raise ValueError('接口格式必须是 Chat Completions 或 Responses')
    endpoint = urlsplit(str(provider.get('base_url') or ''))
    path = endpoint.path.rstrip('/')
    if path.endswith('/chat/completions'):
        return 'chat_completions'
    if path.endswith('/responses') or endpoint.hostname == 'api.openai.com':
        return 'responses'
    return 'chat_completions'


def saved_provider(provider):
    """Expose old CLI profiles for reconfiguration without reusing a stale API endpoint."""
    result = {k: v for k, v in provider.items() if not k.startswith('cli_')}
    if (provider.get('transport') or provider.get('provider_type') or 'api') != 'api':
        result.update(base_url='', model='', extra_params={})
        result.pop('api_key', None)
    result.pop('provider_type', None)
    result['transport'] = 'api'
    result['api_mode'] = api_mode(result)
    return result
