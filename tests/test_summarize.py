import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch
import httpx
from openai import InternalServerError, RateLimitError
from src.fetchers.base import RawItem
from src.summarize import summarize

ITEMS = [RawItem('Example', 'rss', 'Test', 'Content', 'https://example.com')]

def response(text='A real digest', reason='stop'):
    return SimpleNamespace(choices=[
        SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=reason)
    ])

class SummarizeTests(unittest.TestCase):
    def setUp(self):
        self.patcher = patch('src.summarize.OpenAI')
        self.factory = self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.call = self.factory.return_value.chat.completions.create
        self.call.side_effect = lambda **kwargs: response()

    @patch.dict('os.environ', {}, clear=True)
    def test_migrated_default(self):
        self.assertEqual(summarize(ITEMS, api_key='test'), 'A real digest')
        args = self.call.call_args.kwargs
        self.assertEqual(args['model'], 'gemini-3.5-flash-lite')
        self.assertFalse(args['stream'])
        self.assertEqual(args['max_tokens'], 32768)
        self.assertEqual(self.factory.call_args.kwargs['base_url'], 'https://generativelanguage.googleapis.com/v1beta/openai/')

    @patch.dict('os.environ', {'GEMINI_MODEL': 'custom-model'})
    def test_configurable_model(self):
        summarize(ITEMS, api_key='test')
        self.assertEqual(self.call.call_args.kwargs['model'], 'custom-model')
        summarize(ITEMS, api_key='test', model='explicit-model')
        self.assertEqual(self.call.call_args.kwargs['model'], 'explicit-model')

    @patch('src.summarize.time.sleep')
    def test_rate_limit_must_fail(self, sleep):
        self.call.side_effect = RateLimitError('rate limited', response=httpx.Response(429,request=httpx.Request('POST','https://example.com')), body={'error':{'code':'rate_limit_reached'}})
        with self.assertRaises(RuntimeError):
            summarize(ITEMS, api_key='test')
        self.assertEqual(self.call.call_count, 3)

    def unavailable(self):
        request = httpx.Request('POST', 'https://example.com')
        return InternalServerError('unavailable', response=httpx.Response(503, request=request), body=None)

    @patch('src.summarize.time.sleep')
    def test_503_then_success(self, sleep):
        self.call.side_effect = [self.unavailable(), self.unavailable(), response()]
        self.assertEqual(summarize(ITEMS, api_key='test'), 'A real digest')
        self.assertEqual(sleep.call_args_list, [call(30), call(60)])

    @patch('src.summarize.time.sleep')
    @patch('src.summarize.httpx.post')
    def test_bilingual_503_reduces_third_request(self, post, sleep):
        post.return_value = httpx.Response(200, json={'candidates': [{
            'finishReason': 'STOP', 'content': {'parts': [{'text': '动态 / News'}]}
        }]})
        items = [RawItem('Example', 'rss', 'Test', '文' * 5000, 'https://example.com')]
        self.call.side_effect = [self.unavailable(), self.unavailable()]
        result = summarize(items, api_key='test', language='bilingual')
        first, second = self.call.call_args_list
        self.assertEqual(first, second)
        self.assertIn('精选版 / Selected Highlights', result)
        post.assert_called_once()
        self.assertTrue(post.call_args.args[0].endswith(':generateContent'))
        body = post.call_args.kwargs['json']
        self.assertEqual(body['generationConfig']['maxOutputTokens'], 8192)
        payload = body['contents'][0]['parts'][0]['text']
        entry = json.loads(payload)['sources']['rss'][0]
        self.assertEqual(entry['content'], '文' * 800)
        self.assertEqual(entry['link'], 'https://example.com')
        self.assertEqual(len(items[0].content), 5000)

    @patch.dict('os.environ', {'EMAIL_USER': 'test@163.com', 'EMAIL_PASSWORD': 'mock'}, clear=True)
    @patch('src.runner.fetch_all', return_value=ITEMS)
    @patch('src.email_sender.send_email')
    @patch('src.summarize.time.sleep')
    @patch('src.summarize.httpx.post')
    def test_persistent_503_stops_delivery(self, post, sleep, send, fetch):
        post.return_value = httpx.Response(503, json={'error': {'status': 'UNAVAILABLE'}})
        from src.runner import run
        self.call.side_effect = self.unavailable()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, 'HTTP 503'):
                run('sources.example.yaml', tmp, api_key='test')
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertEqual(self.call.call_count, 2)
        post.assert_called_once()
        self.assertEqual(sleep.call_args_list, [call(30), call(60)])
        send.assert_not_called()

    @patch('src.summarize.time.sleep')
    @patch('src.summarize.httpx.post')
    def test_native_rejects_truncated_or_empty_output(self, post, sleep):
        self.call.side_effect = self.unavailable()
        for reason, text in [('MAX_TOKENS', 'partial'), ('STOP', '')]:
            with self.subTest(reason=reason):
                post.return_value = httpx.Response(200, json={'candidates': [{
                    'finishReason': reason, 'content': {'parts': [{'text': text}]}
                }]})
                with self.assertRaisesRegex(RuntimeError, '原生摘要未完成'):
                    summarize(ITEMS, api_key='test', language='bilingual')

    def test_missing_candidate_fails(self):
        self.call.side_effect = lambda **kwargs: SimpleNamespace(choices=[])
        with self.assertRaisesRegex(RuntimeError, '未返回摘要候选'):
            summarize(ITEMS, api_key='test')

    def test_empty_and_truncated_responses_fail(self):
        for text, reason in [('', 'stop'), (None, 'stop'), ('partial', 'length'), ('partial', None)]:
            with self.subTest(text=text, reason=reason):
                self.call.side_effect = lambda **kwargs: response(text, reason)
                with self.assertRaises(RuntimeError):
                    summarize(ITEMS, api_key='test')

    @patch('src.runner.fetch_all', return_value=ITEMS)
    @patch('src.runner.summarize', side_effect=RuntimeError('API failed'))
    @patch('src.runner.load_config', return_value={'sources': []})
    def test_runner_writes_nothing_when_generation_fails(self, *_):
        from src.runner import run
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                run(output_dir=tmp, api_key='test')
            self.assertEqual(list(Path(tmp).iterdir()), [])


class BriefTests(unittest.TestCase):
    @patch.dict('os.environ', {'EMAIL_USER': 'test@163.com', 'EMAIL_PASSWORD': 'mock'}, clear=True)
    @patch('src.email_sender.smtplib.SMTP_SSL')
    @patch('src.summarize.OpenAI')
    @patch('src.runner.fetch_all', return_value=ITEMS)
    def test_daily_brief(self, fetch, client, smtp):
        from src.runner import run
        from email import message_from_bytes, policy
        create = client.return_value.chat.completions.create
        create.return_value = response('今日要点 / Highlights\n[Newsletter - [AINews] Story](https://example.com)')
        server = smtp.return_value.__enter__.return_value
        server.sendmail.return_value = {}
        with tempfile.TemporaryDirectory() as tmp:
            run('sources.example.yaml', tmp, api_key='test')
            report, = Path(tmp).glob('*.md')
            self.assertIn('Intelligence Brief', report.read_text())
        sources = fetch.call_args.args[0]
        self.assertEqual(len(sources), 40)
        self.assertEqual(len({s['url'] for s in sources if s['type'] == 'rss'}), 38)
        self.assertEqual({s['type'] for s in sources if s['type'] != 'rss'},
                         {'follow_builders_x', 'follow_builders_podcasts'})
        self.assertIn('Chinese and English', create.call_args.kwargs['messages'][0]['content'])
        self.assertEqual(smtp.call_args.args, ('smtp.163.com', 465))
        msg = message_from_bytes(server.sendmail.call_args.args[2], policy=policy.default)
        self.assertIn('Intelligence Brief', msg['Subject'])
        html = msg.get_body().get_content()
        self.assertIn('今日要点 / Highlights', html)
        self.assertIn('<a href="https://example.com"', html)
        self.assertIn('>Newsletter - [AINews] Story</a>', html)


if __name__ == '__main__':
    unittest.main()
