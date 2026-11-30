import pytest
from api.itemit_client import ItemitClient


def test_short_page_with_unreached_reported_total_fails_closed():
    with pytest.raises(RuntimeError, match='Pagination stopped'):
        ItemitClient._paginate(lambda skip, limit: {'results': [{'id': '1'}], 'total': 5}, 'items', limit=100)


def test_empty_page_before_reported_total_fails_closed():
    with pytest.raises(RuntimeError, match='Pagination stopped'):
        ItemitClient._paginate(lambda skip, limit: {'results': [], 'total': 5}, 'items')
