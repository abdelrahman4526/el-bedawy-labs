import logging
import os
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


def resolve_base_url(page_id):
    """Never route a registered page to an unrelated WAHA instance."""
    page_id = str(page_id or '').strip()
    if not page_id:
        raise ValueError('WAHA page_id is required')
    configured = [(os.getenv(f'WAHA{i}_PAGE_ID'), os.getenv(f'WAHA{i}_BASE_URL'))
                  for i in range(1, 6)]
    matches = [url for mapped_id, url in configured if mapped_id and mapped_id.strip() == page_id]
    if len(matches) != 1 or not matches[0]:
        # An explicit single-instance binding is allowed, never a blind fallback.
        if not any(mapped_id or url for mapped_id, url in configured) and os.getenv('WAHA_DEFAULT_PAGE_ID') == page_id:
            base_url = os.getenv('WAHA_API_URL')
        else:
            raise ValueError(f'No unique WAHA instance mapping for page_id={page_id}')
    else:
        base_url = matches[0]
    parsed = urlparse((base_url or '').strip())
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/'):
        raise ValueError('Invalid WAHA base URL')
    return parsed.geturl().rstrip('/')
