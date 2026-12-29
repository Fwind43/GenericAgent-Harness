"""Offline tests for the built-in ga-adaptive-context plugin."""
import importlib.util
import os
import re
from pathlib import Path
import shutil
import socket
import sys
import threading
from types import SimpleNamespace

import pytest

import ga_harness
import time

NAME = 'ga-adaptive-context'
ROOT = Path(ga_harness.__file__).resolve().parent / 'plugins' / NAME


def _load_policy():
    # Plugin directories are not importable packages; load the module by path.
    spec = importlib.util.spec_from_file_location('gac_policy_under_test', ROOT / 'policy.py')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_policy = _load_policy()
ceiling, check_rules, cut_cold = _policy.ceiling, _policy.check_rules, _policy.cut_cold
learn, match_rule, plan = _policy.learn, _policy.match_rule, _policy.plan
parse_limits, parse_rules = _policy.parse_limits, _policy.parse_rules


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.upper().startswith('GAH_'):
            monkeypatch.delenv(key)
    monkeypatch.setenv('GAH_HOME', str(tmp_path / 'home'))
    monkeypatch.chdir(tmp_path)

    def offline(*a, **kw):
        pytest.fail('unexpected network call')

    monkeypatch.setattr(socket.socket, 'connect', offline)
    monkeypatch.setattr(socket.socket, 'connect_ex', offline)
    monkeypatch.setattr(socket, 'getaddrinfo', offline)


def test_limits():
    for bad in ('', None, '[]', 'no', '{"x":8,"x":10}', '{"x":true}',
                '{"x":0}', '{"x":2000001}', '{"x":"3"}', '{"*":200}'):
        assert not parse_limits(bad)
    assert parse_limits('{"A":40000,"b":3.0}') == {'A': 40000}


def test_plan_weighs_a_cut_against_cached_history():
    def best(hit, price=5, limit=150_000):
        return plan(32_000, limit, 0.6, (hit,) * 3, price)

    windows = [best(hit).window for hit in (0, 0.5, 0.9, 1)]
    assert windows[:2] == [32_000] * 2 and 32_000 < windows[2] < windows[3] < 150_000
    assert best(0).reason == 'floor' and best(1).reason == 'cache'
    assert best(1, price=50).window < best(1).window
    assert plan(32_000, 150_000, 0.6, (0, 0), 5) == best(1)  # too few readings to judge
    assert best(1, limit=40_000)[::2] == (40_000, 'limit')
    assert best(1, limit=20_000) == (20_000, 0.6, 'capacity')
    for hit in (0, 0.9, 1):  # headroom never changes what a cut keeps
        assert best(hit).keep * best(hit).window == pytest.approx(0.6 * 32_000)


def test_cold_cut_needs_half_the_headroom_in_use():
    best = plan(32_000, 150_000, 0.6, (0.95,) * 3, 5)
    middle = 3 * best.window * (1 + best.keep) / 2
    assert not cut_cold(best, middle - 1) and cut_cold(best, middle + 1)


def test_rate_and_ceiling():
    assert learn(500, 1000) == 0.5
    assert learn(10, 1000) == 0.25 and learn(5000, 1000) == 1.5
    for bad in (None, True, 0, -1, 1.0):
        assert learn(bad, 1000) is None
    assert learn(500, 0) is None
    assert ceiling(256000, 1000, None) == 1000
    assert ceiling(256000, 1000, 0.5) == 128000
    assert ceiling(300, 1000, 0.5) == 150


def report(rt, core, sess, tokens, name=None, fresh=True):
    """What GA records for a finished request, then the llm_after hook."""
    core.STATS.update(session=name or sess.name, inp=tokens,
                      t_start=core.STATS.get('t_start', 0) + int(fresh))
    rt.ctx.waterfall('ga.llm_after', {'client': SimpleNamespace(backend=sess)})


def entry(name, **cfg):
    return {'name': name, 'disabled': False, 'config': cfg}


def store_prices(table):
    """Save an online price table where the plugin looks for it."""
    from ga_harness import paths
    spec = importlib.util.spec_from_file_location('stored_prices', ROOT / 'prices.py')
    prices = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prices)
    paths.home().mkdir(parents=True, exist_ok=True)
    prices.save(paths.home() / (NAME + '-prices.json'), 'etag', table)


UNCAPPED = {'focus_tokens': 2_000_000}  # Lifts the accuracy cap. Capacity still limits.


@pytest.fixture
def adapter(tmp_path, monkeypatch, request):
    from ga_harness.kernel import Runtime
    from ga_harness.kernel.loader import discover, mount

    directory = tmp_path / NAME
    directory.mkdir()
    config = dict(getattr(request, 'param', {}))
    # The tiny fake sessions (context_win=1000) predate the GA-default floor;
    # scale that floor down unless a test asks for the real one.
    floor = config.pop('_floor', 600)
    if '_prices' in config:
        store_prices(config.pop('_prices'))
    for fn in ('main.py', 'policy.py', 'prices.py', 'plugin.toml'):
        shutil.copyfile(ROOT / fn, directory / fn)
    rt = Runtime()
    seen = []
    kept = []

    class Session:
        context_win = 1000
        name = 'a'

    class Mixin(Session):
        pass

    def trim(history, sess):
        core.intervals.append(getattr(sess, 'cut_msg_interval', 7))
        sess._cd = vars(sess).get('_cd', 0) + 1  # GA compresses on every 7th of these calls.
        seen.append(sess.context_win)
        kept.append(getattr(sess, 'trim_keep_rate', None))
        if history == ['error']:
            raise RuntimeError('native')
        return 'native-result'

    def compress(messages, keep_recent=10, max_len=800):
        # GA's periodic compression: shortens all but the latest messages in place.
        for n in range(len(messages) - keep_recent):
            messages[n] = messages[n][:max_len]

    core = SimpleNamespace(BaseSession=Session, MixinSession=Mixin,
                           trim_messages_history=trim, compress_history_tags=compress,
                           _message_cost=lambda msg: len(msg),
                           STATS={}, kept=kept, intervals=[])
    monkeypatch.setitem(sys.modules, 'llmcore', core)
    rt.ctx.provide('ga.hooks', object())
    rt.ctx.provide('run.context', {})
    events = []
    rt.ctx.provide('run.host', SimpleNamespace(events=events, emit=lambda *args: events.append(args)))
    mount(rt, [entry(NAME, model_limits='{"allowed":4000}', debug=True, **config)], discover([tmp_path]))
    assert rt.handles[NAME].state == 'active'
    if floor is not None:
        mods = [m for m in list(sys.modules.values())
                if getattr(m, 'official_floor', None) and hasattr(m, 'GA_DEFAULT_WINDOW')]
        assert mods
        for mod in mods:
            monkeypatch.setattr(mod, 'GA_DEFAULT_WINDOW', floor)

    def arm(sess, key='allowed', tools=False):
        client = SimpleNamespace(backend=sess, _gah_key=key)
        data = {'client': client, 'messages': [{'tool_results': ['private'] if tools else []}]}
        assert rt.ctx.waterfall('ga.llm_before', data) is data
    try:
        yield rt, core, arm, seen
    finally:
        rt.dispose()
        assert core.trim_messages_history is trim


@pytest.mark.parametrize('adapter', [{}, {'cache_first': False}], indirect=True)
def test_compression_waits_until_it_pays(adapter):
    rt, core, arm, _ = adapter
    sess = core.BaseSession()
    sess.cut_msg_interval = 8
    costly = ['x' * 900] + ['x' * 100] * 10  # saves 100 units, rereads 1800
    cheap = ['x' * 2800] + ['x'] * 10  # saves 2000 units, rereads 810
    for calls, history in ((7, costly), (7, cheap), (6, costly)):
        sess._cd = calls  # GA compresses on every 8th call here.
        arm(sess)
        core.trim_messages_history(list(history), sess)
        assert sess.cut_msg_interval == 8
    enabled = rt.handles[NAME].config.get('cache_first', True)
    assert core.intervals == [sys.maxsize if enabled else 8, 8, 8]
    del sess.cut_msg_interval
    sess._cd = 6  # Without a setting of its own, a session compresses on every 7th call.
    arm(sess)
    with pytest.raises(RuntimeError, match='native'):
        core.trim_messages_history(['error'], sess)
    assert core.intervals[-1] == (sys.maxsize if enabled else 7)
    assert 'cut_msg_interval' not in vars(sess)


def test_one_shot_scope_and_no_body_logging(adapter, capsys):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    arm(sess, tools=True)
    core.trim_messages_history([], core.BaseSession())
    assert core.trim_messages_history(['private' * 200], sess) == 'native-result'
    core.trim_messages_history([], sess)
    assert seen == [1000] * 3 and core.kept == [None, pytest.approx(0.36), None]
    assert sess.context_win == 1000 and 'trim_keep_rate' not in vars(sess)
    err = capsys.readouterr().err
    assert 'reason=limit' in err and 'private' not in err and 'allowed' not in err
    arm(sess)
    rt.ctx.waterfall('ga.llm_after', {})
    core.trim_messages_history([], sess)
    assert seen[-1] == 1000


def test_budget_events_are_minimal_and_refresh_on_hold(adapter):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    for n in (200, 201):
        arm(sess, tools=True)
        core.trim_messages_history(['private' * n], sess)
    event = 'plugin.ga-adaptive-context.budget'
    assert rt.ctx.get('run.host').events == [
        (event, dict(original=1000, window=1000, limit=1000, cost=1400, reason='limit')),
        (event, dict(original=1000, window=1000, limit=1000, cost=1407, reason='limit')),
    ]
    assert seen == [1000, 1000] and sess.context_win == 1000


@pytest.mark.parametrize('adapter', [{'show_indicator': False}, {}], indirect=True)
def test_indicator_failure_or_disabled_does_not_affect_trim(adapter, capsys):
    rt, core, arm, seen = adapter
    host = rt.ctx.get('run.host')

    def broken(*args):
        host.events.append(args)
        raise OSError('host unavailable')

    host.emit = broken
    sess = core.BaseSession()
    arm(sess)
    assert core.trim_messages_history(['private'], sess) == 'native-result'
    assert core.kept == [pytest.approx(0.36)] and sess.context_win == 1000
    assert 'window=1000' in capsys.readouterr().err
    assert len(host.events) == int(rt.handles[NAME].config.get('show_indicator', True))


def test_model_match_and_mixin(adapter):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    arm(sess)
    core.trim_messages_history(['x' * 1000], sess)
    report(rt, core, sess, 500)  # 0.5 tokens per unit: 4000 tokens hold a 2000 window
    for key in ('allowed', 'Allowed', None):
        arm(sess, key)
        core.trim_messages_history(['x' * 5000], sess)
    mix = core.MixinSession()
    arm(mix)
    core.trim_messages_history([], mix)
    assert seen == [1000, 2000, 1000, 1000, 1000]


def test_unlisted_model_grows_toward_default_capacity(adapter):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    arm(sess, 'other', tools=True)
    core.trim_messages_history(['x' * 9000], sess)
    assert seen == [1000]  # nothing measured yet: native ceiling
    report(rt, core, sess, 4500)
    arm(sess, 'other', tools=True)
    core.trim_messages_history(['x' * 9000], sess)
    assert seen[-1] * 3 >= 9000 and sess.context_win == 1000
    assert rt.ctx.get('run.host').events[-1][1]['limit'] == 40000


@pytest.mark.parametrize('adapter,original,expected', [
    ({**UNCAPPED, 'default_capacity': 200_000}, 1000, 100_000),
    ({'default_capacity': 2_000}, 5000, 1_000),
    ({'default_capacity': 0}, 1000, 40_000),
    ({'default_capacity': True}, 1000, 40_000),
    ({'default_capacity': 2_000_001}, 1000, 40_000),
], indirect=['adapter'])
def test_default_capacity_setting(adapter, original, expected):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    sess.context_win = original
    arm(sess, 'other', tools=True)
    core.trim_messages_history(['x' * 9000], sess)
    report(rt, core, sess, 4500)  # 0.5 tokens per unit -> limit = capacity / 2
    arm(sess, 'other', tools=True)
    core.trim_messages_history(['x' * 9000], sess)
    assert rt.ctx.get('run.host').events[-1][1]['limit'] == expected


@pytest.mark.parametrize('adapter', [{'_floor': None}], indirect=True)
def test_automatic_window_never_drops_below_ga_default(adapter):
    rt, core, arm, seen = adapter
    events = rt.ctx.get('run.host').events
    sess = core.BaseSession()
    sess.context_win, sess.model = 38_000, 'gpt-x'
    arm(sess, 'other')
    core.trim_messages_history(['x' * 1000], sess)
    assert seen[-1] == 38_000  # not 60% of the native window
    # A dense tokenizer shrinks the capacity ceiling (80K * .75 / 1.5 / 3 = 13.3K); the floor wins.
    report(rt, core, sess, 3000)
    for _ in range(5):
        arm(sess, 'other')
        core.trim_messages_history(['x' * 1000], sess)
        assert seen[-1] == 38_000
    assert events[-1][1]['limit'] == 38_000 and sess.context_win == 38_000
    # DeepSeek's native default is 80K; a smaller configured window is its own floor.
    deep, small = core.BaseSession(), core.BaseSession()
    deep.context_win, deep.model = 80_000, 'deepseek-chat'
    small.context_win, small.model = 20_000, 'gpt-x'
    for s in (deep, small):
        arm(s, 'other')
        core.trim_messages_history(['x' * 1000], s)
    assert seen[-2:] == [80_000, 20_000]


@pytest.mark.parametrize('adapter,key,first', [
    ({'_floor': None}, 'other', 53_333),  # 64K / .4 / 3, before anything is measured
    ({**UNCAPPED, '_floor': None}, 'other', 62_500),  # 200K * .75 / .8 / 3
    ({'_floor': None, 'default_capacity': 160_000}, 'other', 50_000),
    ({'_floor': None}, 'allowed', 1_250),
    ({'_floor': None, 'manual_rules': '[{"pattern":"*claude*","window":32000,"max_window":40000}]'},
     'other', 40_000),
], indirect=['adapter'])
def test_claude_defaults_give_way_to_user_settings(adapter, key, first):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    sess.context_win, sess.model = 38_000, 'anthropic/Claude-Opus-5-6'
    arm(sess, key)
    core.trim_messages_history(['x' * 1000], sess)
    assert seen[-1] == first


@pytest.mark.parametrize('adapter', [{**UNCAPPED, '_floor': None}], indirect=True)
def test_claude_plans_with_its_own_cache_price(adapter):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    sess.context_win, sess.model = 38_000, 'claude-opus-5-6'
    for _ in range(2):
        arm(sess, 'other')
        core.trim_messages_history(['x' * 1000], sess)
        report(rt, core, sess, 500)  # 0.5 tokens per unit -> limit = 100K
    # Cached input costs 4% for this model and 10% for unlisted ones.
    usual = plan(38_000, 100_000, 0.6, (), 10).window
    assert usual < seen[-1] == plan(38_000, 100_000, 0.6, (), 4).window < 100_000


@pytest.mark.parametrize('adapter, price, limit', [
    ({**UNCAPPED, '_prices': {'claude opus 5 6': [20, 200_000]}}, 20, 100_000),
    ({**UNCAPPED, '_prices': {'claude opus 5 6': [4, 120_000]}}, 4, 60_000),
    ({**UNCAPPED, '_prices': {'gpt 5 5': [20, 120_000]}}, 4, 100_000),  # not listed: built-in values
    ({**UNCAPPED, '_prices': {'claude opus 5 6': [20, 120_000]}, 'online_prices': False}, 4, 100_000),
], indirect=['adapter'])
def test_online_prices_come_before_the_built_in_ones(adapter, price, limit):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    sess.context_win, sess.model = 38_000, 'claude-opus-5-6'
    for _ in range(2):
        arm(sess, 'other')
        core.trim_messages_history(['x' * 1000], sess)
        report(rt, core, sess, 500)  # 0.5 tokens per unit -> limit = half the capacity
    assert rt.ctx.get('run.host').events[-1][1]['limit'] == limit
    assert seen[-1] == plan(600, limit, 0.6, (), price).window  # the fixture's floor is 600


@pytest.mark.parametrize('adapter, tokens, window', [
    ({'_floor': None}, 500, 42_666),  # 64K / .5 / 3, although a larger window would cost less
    ({'_floor': None}, 620, 38_000),  # never below GA's default
    ({'_floor': None, 'focus_tokens': 72_000}, 500, 48_000),
    ({'_floor': None, 'focus_tokens': True}, 500, 42_666),
], indirect=['adapter'])
def test_automatic_window_stops_where_input_gets_long(adapter, tokens, window):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    sess.context_win, sess.model = 38_000, 'claude-opus-5-6'
    for _ in range(2):
        arm(sess, 'other')
        core.trim_messages_history(['x' * 1000], sess)
        report(rt, core, sess, tokens)
    event = rt.ctx.get('run.host').events[-1][1]
    assert (seen[-1], event['limit'], event['reason']) == (window, window, 'focus')


@pytest.mark.parametrize('adapter', [
    {'_floor': None, 'manual_rules': '[{"pattern":"*claude*","window":38000,"max_window":90000}]'},
], indirect=True)
def test_manual_range_may_go_past_the_accuracy_cap(adapter):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    sess.context_win, sess.model = 38_000, 'claude-opus-5-6'
    for _ in range(2):
        arm(sess, 'other')
        core.trim_messages_history(['x' * 1000], sess)
        report(rt, core, sess, 500)
    assert seen[-1] == plan(38_000, 90_000, 0.6, (), 4).window > 42_666


def test_foreign_or_stale_usage_is_ignored(adapter):
    rt, core, arm, seen = adapter
    sess, other = core.BaseSession(), core.BaseSession()
    for kw in (dict(name='b'), dict(fresh=False)):
        arm(sess, 'other')
        core.trim_messages_history(['x' * 1000], sess)
        report(rt, core, sess, 500, **kw)
    arm(sess, 'other')
    core.trim_messages_history(['x' * 1000], sess)
    report(rt, core, other, 500)
    report(rt, core, sess, 500)  # one trim pairs with at most one reading
    arm(sess, 'other', tools=True)
    core.trim_messages_history(['x' * 9000], sess)
    assert seen[-1] == 1000
    assert rt.ctx.get('run.host').events[-1][1]['limit'] == 1000


def test_cut_keeps_the_floor_share_and_rate_is_restored(adapter):
    rt, core, arm, seen = adapter
    sess, pinned = core.BaseSession(), core.BaseSession()
    pinned.trim_keep_rate = 0.5
    for target in (sess, pinned):
        arm(target)
        core.trim_messages_history(['x' * 1000], target)
    # 0.6 and 0.5 of the 600 floor, expressed against the 1000 window.
    assert core.kept == pytest.approx([0.36, 0.3]) and seen == [1000, 1000]
    assert 'trim_keep_rate' not in vars(sess) and pinned.trim_keep_rate == 0.5
    sess.trim_keep_rate = 'bad'
    arm(sess)
    core.trim_messages_history(['x' * 1600], sess)
    assert core.kept[-1] == 'bad' and sess.trim_keep_rate == 'bad'


@pytest.mark.parametrize('idle,model,cut', [
    (3700, 'gpt-x', True), (3500, 'gpt-x', False), (3700, 'deepseek-chat', False),
    (4 * 86400, 'deepseek-chat', True), (None, 'gpt-x', False), (OSError('gone'), 'gpt-x', False)])
def test_first_request_after_the_cache_expired_cuts_early(adapter, idle, model, cut):
    rt, core, arm, seen = adapter
    host, asked = rt.ctx.get('run.host'), []

    def call(service, timeout):
        asked.append(service)
        if isinstance(idle, Exception):
            raise idle
        return idle

    host.call = call
    sess = core.BaseSession()
    sess.model = model
    # Compressing this saves 100 units and rereads 2400, so it has to wait while they are cached.
    history = ['x' * 900] + ['x' * 160] * 10
    for _ in range(2):  # the second request finds the cache the first one wrote
        sess._cd = 6  # GA compresses on every 7th call.
        arm(sess)
        core.trim_messages_history(list(history), sess)
    assert seen == [833 if cut else 1000, 1000] and asked == [NAME]
    assert core.intervals == [7 if cut else sys.maxsize, sys.maxsize]
    assert core.kept[0] * seen[0] == pytest.approx(core.kept[1] * seen[1])  # same target
    assert [e[1]['reason'] for e in host.events] == ['idle' if cut else 'limit', 'limit']
    assert {e[1]['window'] for e in host.events} == {1000}


def test_failure_preserves_native_behavior(adapter):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    arm(sess)
    with pytest.raises(RuntimeError, match='native'):
        core.trim_messages_history(['error'], sess)
    assert core.kept == [pytest.approx(0.36)] and sess.context_win == 1000
    arm(sess)
    core.trim_messages_history([None], sess)  # len(None) fails in the estimator
    assert seen == [1000, 1000] and core.kept[1] is None


MANUAL = ('[{"pattern":"gpt-*","window":3000,"keep":80},'
          '{"pattern":"gpt-exact","window":5000,"keep":100}]')


def test_manual_rules_validation_and_matching():
    rules = check_rules([{'pattern': ' gpt-* ', 'window': 3000, 'keep': 80},
                         {'pattern': 'gpt-exact', 'window': 5000, 'keep': 100},
                         {'pattern': 'a?c', 'window': 1000, 'keep': 10}])
    assert rules[0] == {'pattern': 'gpt-*', 'window': 3000, 'keep': 80}
    assert parse_rules(MANUAL) == rules[:2]
    # An exact pattern wins over an earlier wildcard; matching ignores case.
    assert match_rule(rules, 'GPT-Exact')['window'] == 5000
    assert match_rule(rules, 'gpt-4o')['window'] == 3000
    assert match_rule(rules, 'ABC')['window'] == 1000
    # Only * and ? are wildcards, and the whole key must match.
    assert match_rule(rules, 'my-gpt-4o') is None and match_rule(rules, 'abbc') is None
    assert match_rule(check_rules([{'pattern': 'a.c[1]', 'window': 1000, 'keep': 50}]), 'abc1') is None
    assert match_rule(rules, None) is None and match_rule(rules, '') is None
    for bad in ({}, [1], [{'pattern': '', 'window': 3000, 'keep': 80}],
                [{'pattern': 'x' * 121, 'window': 3000, 'keep': 80}],
                [{'pattern': 'x', 'window': 999, 'keep': 80}],
                [{'pattern': 'x', 'window': 2_000_001, 'keep': 80}],
                [{'pattern': 'x', 'window': 3000.0, 'keep': 80}],
                [{'pattern': 'x', 'window': True, 'keep': 80}],
                [{'pattern': 'x', 'window': 3000, 'keep': 9}],
                [{'pattern': 'x', 'window': 3000, 'keep': 101}],
                [{'pattern': 'x', 'window': 3000, 'keep': 80}, {'pattern': 'X', 'window': 4000, 'keep': 80}],
                [{'pattern': str(i), 'window': 3000, 'keep': 80} for i in range(41)]):
        with pytest.raises(ValueError):
            check_rules(bad)
    for raw in ('nope', '{}', '[{"pattern":"x"}]', None, 7):
        assert parse_rules(raw) == []


@pytest.mark.parametrize('adapter', [{'manual_rules': MANUAL}], indirect=True)
def test_manual_rule_prefers_request_model_over_config_key(adapter):
    _, core, arm, seen = adapter
    for key, model, expected in [('channel_a', 'gpt-exact', 5000),
                                 ('channel_b', 'gpt-exact', 5000),
                                 ('gpt-exact', 'gpt-4o', 3000),
                                 ('gpt-exact', 'unmatched', 5000)]:
        sess = core.BaseSession()
        sess.model = model
        arm(sess, key)
        core.trim_messages_history(['x' * 9000], sess)
        assert seen[-1] == expected


@pytest.mark.parametrize('adapter', [{'manual_rules': MANUAL}], indirect=True)
def test_manual_rule_pins_window_and_keep_rate(adapter):
    rt, core, arm, seen = adapter
    events = rt.ctx.get('run.host').events
    sess, pinned, other = core.BaseSession(), core.BaseSession(), core.BaseSession()
    pinned.trim_keep_rate = 0.5
    arm(sess, 'gpt-exact')
    core.trim_messages_history(['x' * 9000], sess)
    assert (seen[-1], core.kept[-1]) == (5000, 1.0)
    # Growth, tool turns and a usage report move nothing.
    for cost in (1000, 1150, 1300, 1450):
        arm(sess, 'GPT-4o')
        core.trim_messages_history(['x' * cost], sess)
        assert (seen[-1], core.kept[-1]) == (3000, 0.8)
    report(rt, core, sess, 500)
    arm(sess, 'gpt-4o', tools=True)
    core.trim_messages_history(['x' * 9000], sess)
    assert (seen[-1], core.kept[-1]) == (3000, 0.8)
    assert events[-1][1] == {'original': 1000, 'window': 3000, 'limit': 3000,
                             'cost': 9000, 'reason': 'manual'}
    assert sess.context_win == 1000 and 'trim_keep_rate' not in vars(sess)
    arm(pinned, 'gpt-4o')
    core.trim_messages_history(['x' * 1000], pinned)
    assert core.kept[-1] == 0.8 and pinned.trim_keep_rate == 0.5
    # A model no rule matches stays adaptive.
    arm(other)
    core.trim_messages_history(['x' * 1000], other)
    assert (seen[-1], core.kept[-1]) == (1000, pytest.approx(0.36))
    assert events[-1][1]['reason'] != 'manual'


@pytest.mark.parametrize('adapter', [{'manual_rules': '[{"pattern":"*","window":5}]'}], indirect=True)
def test_malformed_manual_rules_fall_back_to_adaptive(adapter):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    arm(sess)
    core.trim_messages_history(['x' * 1000], sess)
    assert seen == [1000] and core.kept == [pytest.approx(0.36)]


def test_rules_routes_validate_save_and_apply_live(monkeypatch):
    import importlib
    import json
    import types

    package = types.ModuleType('gac_under_test')
    package.__path__ = [str(ROOT)]
    monkeypatch.setitem(sys.modules, 'gac_under_test', package)
    for name in ('main', 'policy'):
        monkeypatch.delitem(sys.modules, 'gac_under_test.' + name, raising=False)
    main = importlib.import_module('gac_under_test.main')

    registered, saved, fail = {}, [], []

    def update_config(name, values):
        if fail:
            raise fail[0]
        saved.append((name, values))

    services = {
        'web.host': SimpleNamespace(register=lambda name, **kw: registered.update(kw) or (lambda: None)),
        'plugin.manager': SimpleNamespace(update_config=update_config),
    }
    ctx = SimpleNamespace(on=lambda *a: None, get=services.get,
                          scope=SimpleNamespace(add=lambda dispose: None))
    config = {'manual_rules': MANUAL}
    main.mount_indicator(ctx, config)
    get, post = registered['routes'][('GET', 'rules')], registered['routes'][('POST', 'rules')]

    status, body = get({})
    assert status == 200 and body['rules'] == parse_rules(MANUAL)
    assert body['window'] == [1000, 2_000_000] and body['keep'] == [10, 100] and body['max'] == 40
    assert body['models'] == []
    row = {'model': 'claude-test', 'key': 'channel_a', 'name': 'Claude'}
    services['models'] = SimpleNamespace(catalog=lambda: {'items': [row]})
    assert get({})[1]['models'] == [row]

    rules = [{'pattern': 'claude-*', 'window': 200000, 'keep': 70}]
    for request in ({'body': {'rules': rules}}, {'body': json.dumps({'rules': rules})}):
        status, body = post(request)
        assert status == 200 and body == {'ok': True, 'rules': rules, 'persisted': True}
    assert saved[-1][0] == NAME and parse_rules(saved[-1][1]['manual_rules']) == rules
    # The live settings dict changes in place, so the next run needs no remount.
    assert parse_rules(config['manual_rules']) == rules
    assert get({})[1]['rules'] == rules

    before = config['manual_rules']
    for bad in (None, {}, {'rules': 'x'}, {'rules': [{'pattern': 'x', 'window': 5, 'keep': 50}]}, '{'):
        status, body = post({'body': bad})
        assert status == 400 and body['error']
    for error, expected in ((RuntimeError('busy'), 409), (ValueError('rejected'), 400)):
        fail[:] = [error]
        status, body = post({'body': {'rules': []}})
        assert status == expected and body['error']
    assert config['manual_rules'] == before and len(saved) == 2


def test_builtin_is_opt_in(tmp_path):
    from ga_harness.kernel import Plugin, Runtime
    from ga_harness.kernel.loader import discover, mount
    from ga_harness.plugin_manager import PluginPreferences, user_plugin_dir
    from ga_harness.worker import HOST_PLUGINS, recipe_for
    import ga_harness

    plugins = Path(ga_harness.__file__).parent / 'plugins'
    dirs = [plugins, user_plugin_dir()]
    assert dirs[1].resolve().is_relative_to(tmp_path.resolve())
    ms = discover(dirs)
    tree = [entry(n) for n in ('ga-hooks', 'ga-core', 'plugin-manager')]
    prefs = PluginPreferences(tmp_path / 'plugins.json', 'test', ms, tree)
    prefs.plugin_dirs = dirs
    rt = Runtime()
    try:
        for name in ('ga-hooks', 'ga-core'):
            def provide(ctx, config, caps=ms[name].provides):
                for cap in caps:
                    ctx.provide(cap, object())
            rt.add(Plugin(name, provide))
        rt.ctx.provide('plugin.catalog', {'preferences': prefs, 'tree': tree})
        mount(rt, [entry('plugin-manager')], ms)
        manager = rt.ctx.get('plugin.manager')
        assert ms[NAME].path.resolve() == ROOT and ms[NAME].version == '0.9.0'
        item = next(i for i in manager.catalog()['items'] if i['name'] == NAME)
        assert item['fields']['default_capacity']['default'] == 80000
        assert item['config']['default_capacity'] == 80000
        for bad in (999, 2_000_001):
            with pytest.raises(ValueError, match='default_capacity'):
                manager.change({'name': NAME, 'enabled': True, 'config': {'default_capacity': bad},
                                'revision': manager.catalog()['revision']})
        registered = {}

        def register(name, **assets):
            assert name == NAME
            assert assets['script'].is_file() and assets['style'].is_file()
            assert set(assets['routes']) == {('GET', 'rules'), ('POST', 'rules')}
            registered[name] = assets
            return lambda: registered.pop(name)

        rt.ctx.provide('web.host', SimpleNamespace(register=register))

        def check(enabled, visible=True):
            assert (NAME in registered) is (enabled and visible)
            item = next(i for i in manager.catalog()['items'] if i['name'] == NAME)
            assert item['enabled'] is enabled
            assert item['state'] == ('active' if enabled else 'disabled')
            recipe = recipe_for(rt.ctx, mode=(HOST_PLUGINS,))
            assert any(m.name == NAME for m, cfg in recipe) is enabled

        check(False)
        for state, visible in ((True, True), (True, False), (True, True), (False, True)):
            manager.change({'name': NAME, 'enabled': state, 'config': {'show_indicator': visible},
                            'revision': manager.catalog()['revision']})
            check(state, visible)
            value = dict(original=1000, window=600, limit=1000, cost=90, reason='cache')
            event = dict(name=f'plugin.{NAME}.budget', data=dict(value, extra='private'),
                         session_id='a', run_id='r', seq=2)
            rt.ctx.emit('run.event', event)
            rt.ctx.emit('run.event', dict(event, data=dict(value, window=False), seq=3))

            def snapshot(sid='a', rid=None, messages=None):
                return rt.ctx.waterfall('web.snapshot', dict(session_id=sid, run_id=rid,
                                        messages=messages or [])).get(NAME)

            assert not snapshot() and not snapshot('b', 'r') and not snapshot('a', 'other')
            expected = dict(value, session_id='a', run_id='r', seq=2) if state and visible else None
            assert snapshot('a', 'r') == snapshot(messages=[{'run_id': 'r'}]) == expected
    finally:
        rt.dispose()


def test_native_history_with_real_hooks(tmp_path, monkeypatch, capsys):
    """Only the current tool result pushes this history past GA's original cap."""
    import importlib.util
    import ga_harness
    from ga_harness.kernel import Runtime
    from ga_harness.kernel.loader import discover, mount

    source = os.getenv('ADAPTIVE_TEST_GA')
    if not source:
        pytest.skip('set ADAPTIVE_TEST_GA to the GA source directory')

    def load(name, relative):
        path = tmp_path / relative
        path.parent.mkdir(exist_ok=True)
        shutil.copyfile(Path(source) / relative, path)
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, mod)
        spec.loader.exec_module(mod)
        return mod

    # Never put a real GA root or its configuration on sys.path.
    monkeypatch.setitem(sys.modules, 'legacy_llmcore', SimpleNamespace())
    monkeypatch.setitem(sys.modules, 'ga_media', None)
    hooks = load('plugins.hooks', 'plugins/hooks.py')
    core = load('llmcore', 'llmcore.py')
    original = core.trim_messages_history
    directory = tmp_path / 'extensions' / NAME
    directory.mkdir(parents=True)
    for fn in ('plugin.toml', 'main.py', 'policy.py', 'prices.py'):
        shutil.copyfile(ROOT / fn, directory / fn)
    manifests = discover([Path(ga_harness.__file__).parent / 'plugins', directory.parent])

    def run(key):
        sess = core.NativeOAISession({'model': 'offline', 'context_win': 1000,
                                      'apibase': 'https://offline.invalid', 'apikey': ''})
        client = core.NativeToolClient(sess)
        client._gah_key = key
        client.log_path = False
        sent = []

        def fake_transport(batch):
            assert sess.context_win == 1000 and 'trim_keep_rate' not in vars(sess)
            sent.append(batch)
            # What GA's transport and usage parser record: half a token per cost unit.
            core.STATS['session'] = sess.name
            core.STATS.update(t_start=len(sent) + id(sess), t_ttft=None)
            core.STATS.update(inp=sum(map(core._message_cost, batch)) // 2, cached=0, out=1)
            yield 'ok'
            return [{'type': 'text', 'text': 'ok'}]

        sess.raw_ask = fake_transport

        def turn(messages):
            data = {'client': client, 'messages': messages}
            hooks.trigger('llm_before', data)
            list(client.chat(messages))
            hooks.trigger('llm_after', data)

        turn([{'role': 'user', 'content': 'w' * 400}])  # a first request to measure
        sess.history = [{'role': role, 'content': [{'type': 'text', 'text': 'x' * 75}]}
                        for _ in range(8) for role in ('user', 'assistant')]
        assert sum(map(core._message_cost, sess.history)) < 3000
        turn([{'role': 'user', 'content': 'next',
               'tool_results': [{'content': 'y' * 1100}]}])
        assert len(sent) == 2 and sess.context_win == 1000
        return sent[1]

    baseline = run('unlisted')
    assert len(baseline) < 17
    rt = Runtime()
    try:
        rt.ctx.provide('run.context', {})
        mount(rt, [entry('ga-hooks'), entry(NAME, model_limits='{"tight":600}', debug=True)],
              manifests)
        assert rt.ctx.get('ga.hooks') is hooks
        expanded = run('unlisted')  # 80K tokens by default
        assert len(expanded) == 17 and sum(map(core._message_cost, expanded)) > 3000
        def limit_of(err):  # the last logged ceiling, in context_win units
            return int(re.findall(r'limit=(\d+) ', err)[-1])

        err = capsys.readouterr().err
        assert 'reason=cache' in err and 'rate=0.4' in err
        assert 39000 < limit_of(err) < 42000  # 80000 * 0.75 / ~0.5 / 3
        tight = run('tight')  # 600 tokens: 300 units, below the native 1000
        # GA never cuts below its last nine messages, which the baseline already reached.
        assert len(tight) == len(baseline) == 9
        assert 295 < limit_of(capsys.readouterr().err) < 305
    finally:
        rt.dispose()
    assert core.trim_messages_history is original and not hooks.has('llm_before')
    assert run('unlisted') == baseline
    print(f'Native messages: baseline={len(baseline)}, default={len(expanded)}, tight={len(tight)}')


DYNAMIC = '[{"pattern":"*","window":64000,"max_window":128000,"cache_price":10}]'


@pytest.mark.parametrize('adapter', [{'manual_rules': DYNAMIC}], indirect=True)
@pytest.mark.parametrize('cached,expected,reason', [
    (490, 84278, 'cache'),  # 98% read back
    (0, 64000, 'floor'),    # nothing read back: extra history costs full price
    (900, 88742, 'cache'),  # more than was sent: dropped, so full hits are assumed
])
def test_price_sensitive_range(adapter, cached, expected, reason):
    rt, core, arm, seen = adapter
    sess = core.BaseSession()
    # The first request has no earlier one to read back, so four give three readings.
    for _ in range(4):
        arm(sess, 'large')
        core.trim_messages_history(['x' * 1000], sess)
        core.STATS['cached'] = cached
        report(rt, core, sess, 500)
    arm(sess, 'large')
    core.trim_messages_history(['x' * 1000], sess)
    assert seen[-1] == expected
    assert rt.ctx.get('run.host').events[-1][1]['reason'] == reason
    arm(sess, 'allowed')
    core.trim_messages_history(['x'], sess)
    assert seen[-1] == 1000  # smaller model capacity overrides the requested floor


@pytest.mark.parametrize('adapter', [{'manual_rules': DYNAMIC}], indirect=True)
def test_new_run_keeps_the_history_the_last_one_held(adapter):
    _, core, arm, seen = adapter
    sess = core.BaseSession()
    # Nothing is measured yet. The floor would cut here, at 3 * 64000.
    arm(sess, 'large')
    core.trim_messages_history(['x' * 200_000], sess)
    assert seen == [88742]


@pytest.mark.parametrize('model,gap,cut', [
    (None, 7200, True),
    (None, 60, False),                    # still cached
    (None, None, False),                  # first run, or another one is still open
    (None, RuntimeError('gone'), False),  # the host cannot answer
    ('deepseek-chat', 7200, False),       # this provider keeps its cache for days
    ('deepseek-chat', 4 * 86400, True),
])
def test_expired_cache_is_cut_early(adapter, model, gap, cut):
    rt, core, arm, seen = adapter
    host, asked = rt.ctx.get('run.host'), []

    def call(service, timeout):
        asked.append(service)
        if isinstance(gap, Exception):
            raise gap
        return gap

    host.call = call
    sess = core.BaseSession()
    sess.model = model
    history = ['x' * 2500]  # fits the window of 3 * 1000, well above what a cut keeps
    arm(sess)
    core.trim_messages_history(history, sess)
    # GA cuts above 3 * context_win. An early cut keeps exactly what a normal one does.
    # The fixture's small floor does not apply to DeepSeek, so more is kept there.
    window, kept = 833 if cut else 1000, 600 if model else 360
    assert seen == [window] and core.kept == [pytest.approx(kept / window)]
    assert (host.events[-1][1]['reason'] == 'idle') is cut
    assert sess.context_win == 1000 and 'trim_keep_rate' not in vars(sess)
    # From here on the process itself knows when it last sent a request.
    arm(sess)
    core.trim_messages_history(history, sess)
    assert asked == [NAME] and seen[-1] == 1000


def test_gap_inside_a_run_needs_no_host(adapter, monkeypatch):
    rt, core, arm, seen = adapter
    asked, clock = [], [time.time()]
    rt.ctx.get('run.host').call = lambda service, timeout: asked.append(service)
    monkeypatch.setattr(time, 'time', lambda: clock[0])
    sess = core.BaseSession()
    for size, wait, window in [
        (2000, 0, 1000),    # a cut would free too little, so nobody is asked
        (2500, 60, 1000),   # still cached
        (2500, 7200, 833),  # a tool ran for two hours
        (2500, 60, 1000),
    ]:
        clock[0] += wait
        arm(sess)
        core.trim_messages_history(['x' * size], sess)
        assert seen[-1] == window
    assert not asked


def test_host_reports_time_since_the_last_run():
    from ga_harness.kernel import Runtime
    from ga_harness.kernel.loader import discover, mount
    rows, served = [], {}

    def register_rpc(service, handler):
        served[service] = handler
        return lambda: served.pop(service)

    rt = Runtime()
    try:
        rt.ctx.provide('ga.hooks', object())
        rt.ctx.provide('plugin.catalog', {})
        rt.ctx.provide('runs', SimpleNamespace(
            register_rpc=register_rpc, listing=lambda sid, limit: rows[:limit] if sid == 's' else []))
        mount(rt, [entry(NAME, show_indicator=False)], discover([ROOT.parent]))

        def ask():
            return served[NAME](None, SimpleNamespace(session_id='s', run_id='now'))

        rows.append({'id': 'now', 'ended': None})
        assert ask() is None  # the session's first run
        rows.append({'id': 'before', 'ended': time.time() - 7200})
        assert 7199 < ask() < 7260
        rows[1]['ended'] = None
        assert ask() is None  # still open, so the cache may be in use
    finally:
        rt.dispose()
    assert not served


@pytest.mark.parametrize('online', [True, False])
def test_host_keeps_prices_fresh_until_unloaded(online):
    from ga_harness.kernel import Runtime
    from ga_harness.kernel.loader import discover, mount

    def refreshers():
        return {t for t in threading.enumerate() if t.name == NAME + '.prices'}

    rt, before = Runtime(), refreshers()
    try:
        rt.ctx.provide('ga.hooks', object())
        rt.ctx.provide('plugin.catalog', {})
        mount(rt, [entry(NAME, show_indicator=False, online_prices=online)], discover([ROOT.parent]))
        started = refreshers() - before
        assert len(started) == online
    finally:
        rt.dispose()
    for thread in started:
        thread.join(5)
        assert not thread.is_alive()


def test_dynamic_validation():
    import json
    policy = _load_policy()
    rule = json.loads(DYNAMIC)[0]
    assert policy.check_rules([rule]) == [rule]
    for bad in [dict(max_window=63000), dict(cache_price=True), dict(cache_price=101)]:
        with pytest.raises(ValueError):
            policy.check_rules([dict(rule, **bad)])


def test_default_profile_ships_it_disabled():
    import tomllib

    profile = Path(ga_harness.__file__).parent / 'profiles' / 'ga-compat.toml'
    entries = [p for p in tomllib.loads(profile.read_text(encoding='utf-8'))['plugins'] if p['name'] == NAME]
    assert entries == [{'name': NAME, 'disabled': True}]


def test_learns_from_session_stats(adapter):
    """Newer GA has no global STATS: the numbers live on the session."""
    rt, core, arm, seen = adapter
    del core.STATS
    sess = core.BaseSession()
    sess.stats = {}
    arm(sess)
    core.trim_messages_history(['x' * 1000], sess)
    sess.stats = {'session': sess.name, 'inp': 500, 't_start': 1}
    rt.ctx.waterfall('ga.llm_after', {'client': SimpleNamespace(backend=sess)})
    arm(sess)
    core.trim_messages_history(['x' * 5000], sess)
    assert seen == [1000, 2000]
