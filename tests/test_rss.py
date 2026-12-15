import unittest
from unittest.mock import patch

from src.fetchers.rss import fetch_rss


class RssTests(unittest.TestCase):
    @patch('src.fetchers.rss._state.save')
    @patch('src.fetchers.rss._state.load', return_value={})
    @patch('src.fetchers.rss.feedparser.parse')
    def test_ancient_and_invalid_dates_do_not_block_new_items(self, parse, *_):
        parse.return_value.entries = [
            {'title': str(year), 'published_parsed': (year, 1, 1, 0, 0, 0, 0, 1, 0)}
            for year in (1, 0)
        ] + [{'title': 'New'}]
        items = fetch_rss('https://example.com', 'Example')
        self.assertEqual([item.title for item in items], ['New'])
