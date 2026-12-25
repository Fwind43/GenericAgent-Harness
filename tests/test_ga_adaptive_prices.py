"""Online model prices of the ga-adaptive-context plugin. No test touches the network."""
import gzip
import importlib.util
import io
import json
import os
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

import ga_harness

PLUGIN = Path(ga_harness.__file__).resolve().parent / 'plugins' / 'ga-adaptive-context'
# Plugin directories are not importable packages; load the module by path.
_spec = importlib.util.spec_from_file_location('gac_prices_under_test', PLUGIN / 'prices.py')
prices = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prices)

OPUS = 'claude-opus-5-5'
STORED = {'format': prices.FORMAT, 'etag': 'one', 'models': {'claude opus 5 5': [10, 200_000]}}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def urlopen(*args, **kwargs):
        raise AssertionError('tests must not use the network')

    monkeypatch.setattr(prices.urllib.request, 'urlopen', urlopen)


def listing(read, full=10, context=1_000_000, **cost):
    """One model as models.dev lists it."""
    return {'cost': {'input': full, 'cache_read': read, **cost}, 'limit': {'context': context}}


def found(name=OPUS, **hosts):
    """[price, capacity] of a model name when each host lists OPUS as given."""
    data = {host: {'models': {OPUS: model}} for host, model in hosts.items()}
    return prices.find(prices.condense(data), name)


@pytest.mark.parametrize('name', [
    OPUS, 'claude-5.5-opus', 'anthropic/claude-opus-5.5', 'Claude-Opus-5-5-20260115',
    'us.anthropic.claude-opus-5-5-20260115-v1:0', 'claude-opus-5-5@20260115',
    'claude-opus-5-5[1m]', 'claude-opus-5-5:beta', 'claude-opus-5-5-thinking'])
def test_spellings_of_one_model(name):
    assert found(name, anthropic=listing(1)) == [10, 200_000]


@pytest.mark.parametrize('name', [
    'claude-opus-5', 'claude-opus-5-6', 'claude-sonnet-5-5', 'claude', '', None])
def test_other_models_stay_unknown(name):
    assert found(name, anthropic=listing(1)) is None


def test_price_sources():
    cheap, dear = listing(1), listing(5)
    assert found(anthropic=cheap, shop=dear, mall=dear)[0] == 10  # the maker's own price
    assert found(shop=cheap, mall=dear, kiosk=dear)[0] == 50  # no maker: most hosts win
    assert found(shop=cheap, mall=cheap, kiosk=dear)[0] == 10
    assert found(openai=dear, shop=cheap, mall=cheap)[0] == 10  # makes other models only
    assert found(anthropic=listing(1, cache_write=12.5))[0] == 8  # writing costs more than input
    data = {'anthropic': {'models': {OPUS: cheap, OPUS + '-20260115': dear}},
            'shop': {'models': {OPUS: dear}}}
    assert prices.find(prices.condense(data), OPUS)[0] == 50  # the maker lists two: hosts vote


def test_capacity_sources():
    def capacity(*contexts, **cost):
        return found(**{f'host{n}': listing(1, context=size, **cost)
                        for n, size in enumerate(contexts)})[1]

    assert capacity(1_000_000) == 200_000  # never more, whatever is listed
    assert capacity(128_000, 1_000_000) == 128_000
    assert capacity(8_000, *[128_000] * 9) == 128_000  # one host in ten may serve less
    # Three quarters of the capacity stay below a long-context surcharge.
    tiers = [{'tier': {'size': size}} for size in (400_000, 120_000)]
    assert capacity(1_000_000, tiers=tiers) == 160_000
    assert capacity(1_000_000, tiers=tiers[:1]) == 200_000


@pytest.mark.parametrize('model', [
    None, {}, {'cost': None}, {'cost': {'input': 10, 'cache_read': 1}},
    listing(None), listing('1'), listing(0), listing(11), listing(float('nan')),
    listing(1, full=0), listing(1, context=0), listing(1, context=None), listing(1, tiers=[None])])
def test_unusable_listings_are_skipped(model):
    data = {'anthropic': {'models': {OPUS: model, 'claude-opus-5-6': listing(1)}},
            'empty': {}, 'none': {'models': None}}
    assert prices.condense(data) == {'claude opus 5 6': [10, 200_000]}


@pytest.mark.parametrize('text', ['', json.dumps(STORED)[:-9], *map(json.dumps, [
    None, [], {}, {**STORED, 'format': 0}, {**STORED, 'models': []},
    {**STORED, 'models': {'x 1': [10]}}, {**STORED, 'models': {'x 1': ['10', 9]}}])])
def test_broken_file_counts_as_no_table(tmp_path, text):
    path = tmp_path / 'prices.json'
    assert prices.load(path) == (None, {})  # missing
    path.write_text(text, encoding='utf-8')
    assert prices.load(path) == (None, {})


def test_out_of_range_entries_are_dropped(tmp_path):
    path, good = tmp_path / 'prices.json', STORED['models']
    bad = {'a 1': [0, 9], 'b 1': [101, 9], 'c 1': [10, 0], 'd 1': [10, 200_001], 'e 1': [10, 9.5]}
    path.write_text(json.dumps({**STORED, 'models': {**good, **bad}}), encoding='utf-8')
    assert prices.load(path) == ('one', good)


def test_refresh(tmp_path, monkeypatch):
    path, asked, answers = tmp_path / 'home' / 'prices.json', [], []
    models = {f'model-{n}': listing(1) for n in range(prices.MIN_MODELS)}
    online = {'shop': {'models': models}}

    def download(etag):
        asked.append(etag)
        answer = answers.pop()
        if isinstance(answer, Exception):
            raise answer
        return answer

    def check(answer, seconds=prices.REFRESH + 60):
        """Refresh while the stored table is ``seconds`` old."""
        if path.exists():
            os.utime(path, (time.time() - seconds,) * 2)
        answers[:] = [answer]
        return prices.refresh(path)

    monkeypatch.setattr(prices, 'download', download)
    assert check(('one', online)) == prices.REFRESH and asked == [None]
    table = prices.load(path)[1]
    assert len(table) == prices.MIN_MODELS and table['model 7'] == [10, 200_000]

    # Still fresh: no request at all.
    assert check(OSError(), 3600) == pytest.approx(prices.REFRESH - 3600, abs=60)
    assert asked == [None]

    # Unchanged online: the stored table counts as fresh again.
    assert check(None) == prices.REFRESH and asked == [None, 'one']
    assert time.time() - path.stat().st_mtime < 60 and prices.load(path) == ('one', table)

    # Dated in the future, as after a clock change: checked now instead of much later.
    assert check(None, -7200) == prices.REFRESH and asked == [None, 'one', 'one']

    # Offline or a changed format: the stored table stays, the next try comes sooner.
    few = {'shop': {'models': dict(list(models.items())[1:])}}
    for bad in (OSError('offline'), ('two', []), ('two', {}), ('two', few)):
        assert check(bad) == prices.RETRY and prices.load(path) == ('one', table)

    # A damaged file is replaced in full, whatever its age.
    path.write_text('{', encoding='utf-8')
    assert check(('two', online), 0) == prices.REFRESH
    assert asked[-1] is None and prices.load(path) == ('two', table)
    assert list(path.parent.iterdir()) == [path]  # no drafts left behind


def test_download(monkeypatch):
    plain, sent = json.dumps({'shop': {}}).encode(), []

    class Response(io.BytesIO):
        headers = {'ETag': 'two'}

    class Packed(Response):
        headers = {'ETag': 'two', 'Content-Encoding': 'gzip'}

    def answer(response):
        def urlopen(request, timeout):
            sent.append(request.get_header('If-none-match'))
            if isinstance(response, int):
                raise urllib.error.HTTPError(request.full_url, response, 'error', {}, None)
            return response

        monkeypatch.setattr(prices.urllib.request, 'urlopen', urlopen)

    for response in (Response(plain), Packed(gzip.compress(plain))):
        answer(response)
        assert prices.download('one') == ('two', {'shop': {}})
    answer(304)
    assert prices.download('one') is None  # unchanged
    assert sent == ['one'] * 3
    answer(500)
    with pytest.raises(urllib.error.HTTPError):
        prices.download()
    assert sent[-1] is None
    monkeypatch.setattr(prices, 'MAX_BODY', len(plain) - 1)
    answer(Packed(gzip.compress(plain)))
    with pytest.raises(ValueError, match='too large'):  # counted after unpacking
        prices.download()


def test_names_without_a_model_are_skipped():
    listing = {'cost': {'input': 1, 'cache_read': 0.1}, 'limit': {'context': 1000}}
    models = dict.fromkeys(('2025-01-01', 'gpt', 'gpt-5'), listing)
    assert prices.condense({'shop': {'models': models}}) == {'gpt 5': [10, 1000]}


def test_word_order_does_not_matter():  # hosts disagree about it
    listing = {'cost': {'input': 1, 'cache_read': 0.1}, 'limit': {'context': 1000}}
    table = prices.condense({'shop': {'models': {'Nano-Omni-Reasoning-30B': listing}}})
    assert prices.find(table, 'nano-omni-30b-reasoning') == [10, 1000]


def test_number_in_parentheses_is_an_option():  # a thinking budget
    assert prices.find({'gemini pro 2 5': [10, 1000]}, 'gemini-2.5-pro(8192)') == [10, 1000]


def test_failed_save_leaves_no_draft(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError('in use')

    monkeypatch.setattr(os, 'replace', fail)
    with pytest.raises(OSError, match='in use'):
        prices.save(tmp_path / 'table.json', 'one', {})
    assert not list(tmp_path.iterdir())


def test_empty_stored_table_is_not_kept(tmp_path, monkeypatch):
    path, asked = tmp_path / 'table.json', []
    prices.save(path, 'one', {})
    monkeypatch.setattr(prices, 'download', asked.append)
    prices.refresh(path)
    assert asked == [None]  # "not changed" would leave the table empty


def test_checks_repeat_until_the_host_stops(monkeypatch):
    waits, pauses = [], [50, 70]

    def wait(seconds):
        waits.append(seconds)
        return len(waits) > 2

    monkeypatch.setattr(prices, 'refresh', lambda path: pauses.pop(0))
    prices.keep_fresh('path', SimpleNamespace(wait=wait))
    assert waits == [15, 50, 70]
