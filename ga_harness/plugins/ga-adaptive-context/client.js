(() => {
  const name = 'ga-adaptive-context';
  const zh = document.documentElement.lang.startsWith('zh');
  const t = (cn, en) => zh ? cn : en;
  const title = t('上下文窗口', 'Context window');
  const reasons = {
    start: t('按起始比例设置', 'Initial budget'),
    hold: t('用量稳定，保持窗口', 'Steady usage, holding budget'),
    pressure: t('历史用量较高', 'High history usage'),
    tools: t('为工具调用预留空间', 'Reserving room for tools'),
    quiet: t('连续三轮低占用，缩小窗口', 'Reduced after three quiet turns'),
    manual: t('手动规则：固定窗口与保留比例', 'Manual rule: fixed window and keep rate'),
    economy: t('估算保留历史更贵，暂不扩窗', 'Expansion would cost more; holding budget'),
    capacity: t('容量保护：暂低于设定下限', 'Capacity guard: below requested minimum'),
  };
  const number = new Intl.NumberFormat(zh ? 'zh-CN' : 'en-US');
  const short = n => n < 10000 ? number.format(n) : `${+(n / 1000).toFixed(1)}k`;

  // ---- Manual rules settings panel -------------------------------------
  const presets = [32000, 64000, 128000, 200000, 256000, 400000, 1000000];
  const compact = n => n >= 1e6 ? `${+(n / 1e6).toFixed(2)}M` : `${+(n / 1000).toFixed(1)}K`;
  const isGlob = pattern => /[*?]/.test(pattern);
  // Mirrors policy.glob: only * and ? are wildcards, case-insensitive, whole key.
  const globTest = pattern => {
    const body = Array.from(pattern, c => c === '*' ? '[\\s\\S]*' : c === '?' ? '[\\s\\S]'
      : c.replace(/[.*+?^${}()|[\]\\\/]/g, '\\$&')).join('');
    const re = new RegExp(`^(?:${body})$`, 'iu');
    return key => re.test(key);
  };
  // Mirrors policy.match_rule: an exact pattern first, then the first glob hit.
  const winner = (rules, key) => {
    const low = key.toLowerCase();
    const exact = rules.findIndex(rule => rule.pattern.trim().toLowerCase() === low);
    if (exact >= 0) return exact;
    return rules.findIndex(rule => {
      const pattern = rule.pattern.trim();
      try { return pattern && globTest(pattern)(key); } catch { return false; }
    });
  };
  let serial = 0;
  const draft = rule => ({ id: ++serial, pattern: rule.pattern, window: String(rule.window), keep: rule.keep ?? 80,
    adaptive: rule.max_window != null, high: String(rule.max_window ?? Math.max(128000, Math.min(2000000, rule.window * 2))),
    economy: rule.cache_price != null, price: String(rule.cache_price ?? 10) });

  function Rules({ api }) {
    const { React, SettingsPanel } = window.GAH;
    const r = React.createElement;
    const { useState, useCallback, useMemo, useRef } = React;
    const [rules, setRules] = useState([]);
    const [meta, setMeta] = useState({ models: [], window: [1000, 2000000], keep: [10, 100], max: 40 });
    const [phase, setPhase] = useState('loading');  // loading | ready | saving | failed
    const [dirty, setDirty] = useState(false);
    const [note, setNote] = useState(null);         // { kind: 'ok' | 'error', text }
    const dirtyRef = useRef(false);
    dirtyRef.current = dirty;

    const load = useCallback(() => {
      if (dirtyRef.current) return;  // Reopening must not discard unsaved edits.
      setPhase('loading');
      api.get('rules').then(data => {
        setRules((data.rules || []).map(draft));
        setMeta({ models: data.models || [], window: data.window, keep: data.keep, max: data.max });
        setNote(null);
        setPhase('ready');
      }, error => {
        setNote({ kind: 'error', text: String(error?.message || error) });
        setPhase('failed');
      });
    }, [api]);

    const change = fn => { setRules(fn); setDirty(true); setNote(null); };
    const patch = (id, part) => change(list => list.map(rule => rule.id === id ? { ...rule, ...part } : rule));
    const move = (index, step) => change(list => {
      const next = list.slice();
      const [item] = next.splice(index, 1);
      next.splice(index + step, 0, item);
      return next;
    });
    const add = () => change(list => [...list, draft({ pattern: '', window: 128000 })]);

    const [lo, hi] = meta.window;
    const problems = useMemo(() => {
      const seen = new Map();
      return rules.map(rule => {
        const pattern = rule.pattern.trim();
        const size = Number(rule.window);
        const key = pattern.toLowerCase();
        const dup = pattern && seen.has(key);
        if (pattern) seen.set(key, true);
        return {
          range: rule.adaptive && (!/^\d+$/.test(rule.high) || Number(rule.high) <= size || Number(rule.high) > hi)
            ? t(`上限须为大于下限且不超过 ${hi} 的整数`, `Maximum must be an integer above minimum and at most ${hi}`)
            : rule.adaptive && rule.economy && (!/^\d+$/.test(rule.price) || +rule.price > 100)
              ? t('价格比例须为 0–100 的整数', 'Enter a whole percentage from 0 to 100') : '',
          pattern: !pattern ? t('请填写模型 ID', 'Enter a model ID')
            : pattern.length > 120 ? t('最多 120 个字符', 'At most 120 characters')
            : dup ? t('与上面的规则重复', 'Duplicates a rule above') : '',
          window: !/^\d+$/.test(rule.window.trim()) || size < lo || size > hi
            ? t(`请填 ${number.format(lo)} – ${number.format(hi)} 的整数`,
                `Enter an integer from ${number.format(lo)} to ${number.format(hi)}`) : '',
        };
      });
    }, [rules, lo, hi]);
    const invalid = problems.some(item => item.pattern || item.window || item.range);
    // Which models each rule actually governs, after precedence.
    const hits = useMemo(() => {
      const lists = rules.map(() => new Set());
      for (const { model, key } of meta.models) {
        let index = model ? winner(rules, model) : -1;
        if (index < 0 && key) index = winner(rules, key);
        if (index >= 0) lists[index].add(model || key);
      }
      return lists.map(list => [...list]);
    }, [rules, meta.models]);

    const save = () => {
      setPhase('saving');
      const body = rules.map(rule => ({ pattern: rule.pattern.trim(), window: Number(rule.window),
        ...(rule.adaptive ? { max_window: Number(rule.high), ...(rule.economy ? { cache_price: Number(rule.price) } : {}) }
          : { keep: rule.keep }) }));
      api.post('rules', { rules: body }).then(data => {
        setRules((data.rules || body).map(draft));
        setDirty(false);
        setNote({ kind: 'ok', text: data.persisted === false
          ? t('已应用，但未能写入磁盘（重启后失效）', 'Applied, but not written to disk (lost on restart)')
          : t('已保存，下一轮对话起生效', 'Saved. Takes effect from the next turn') });
        setPhase('ready');
      }, error => {
        setNote({ kind: 'error', text: t('保存失败：', 'Save failed: ') + String(error?.message || error) });
        setPhase('ready');
      });
    };

    const busy = phase === 'loading' || phase === 'saving';
    const listId = 'gac-models';
    const suggestions = new Map();
    for (const { model, name } of meta.models) {
      if (model && !suggestions.has(model)) suggestions.set(model, name);
    }
    const card = (rule, index) => {
      const problem = problems[index];
      const mine = hits[index];
      const pattern = rule.pattern.trim();
      const size = Number(rule.window);
      const sizeOk = !problem.window;
      let hint;
      if (problem.pattern) hint = r('span', { className: 'gac-bad' }, problem.pattern);
      else if (!meta.models.length) hint = isGlob(pattern)
        ? t('通配规则', 'Wildcard rule') : t('精确匹配', 'Exact match');
      else if (!mine.length) hint = r('span', { className: 'gac-warn' },
        t('当前没有模型由这条规则生效（未匹配，或被更优先的规则接管）',
          'No current model is governed by this rule (no match, or an earlier rule wins)'));
      else hint = [
        t(`生效于 ${mine.length} 个模型：`, `Governs ${mine.length} model${mine.length > 1 ? 's' : ''}: `),
        ...mine.slice(0, 6).map(key => r('code', { key, className: 'gac-chip' }, key)),
        mine.length > 6 ? ` +${mine.length - 6}` : null,
      ];
      return r('li', { key: rule.id, className: 'gac-rule' },
        r('div', { className: 'gac-rule-top' },
          r('span', { className: 'gac-badge' + (isGlob(pattern) ? ' gac-glob' : '') },
            isGlob(pattern) ? t('通配', 'Wildcard') : t('精确', 'Exact')),
          r('input', {
            className: 'gac-input gac-pattern' + (problem.pattern ? ' gac-invalid' : ''), type: 'text', list: listId,
            value: rule.pattern, maxLength: 120, spellCheck: false, autoComplete: 'off', disabled: busy,
            placeholder: t('模型 ID，可用 * 和 ?，例如 claude-*', 'Model ID; * and ? allowed, e.g. claude-*'),
            'aria-label': t('模型 ID', 'Model ID'), 'aria-invalid': !!problem.pattern,
            onChange: event => patch(rule.id, { pattern: event.target.value }),
          }),
          r('div', { className: 'gac-tools' },
            r('button', { type: 'button', className: 'gac-icon', disabled: busy || index === 0,
              title: t('上移（通配规则按顺序匹配）', 'Move up (wildcards match in order)'),
              'aria-label': t('上移', 'Move up'), onClick: () => move(index, -1) }, '↑'),
            r('button', { type: 'button', className: 'gac-icon', disabled: busy || index === rules.length - 1,
              title: t('下移', 'Move down'), 'aria-label': t('下移', 'Move down'), onClick: () => move(index, 1) }, '↓'),
            r('button', { type: 'button', className: 'gac-icon gac-remove', disabled: busy,
              title: t('删除', 'Remove'), 'aria-label': t('删除规则', 'Remove rule'),
              onClick: () => change(list => list.filter(item => item.id !== rule.id)) }, '✕'))),
        r('p', { className: 'gac-hint' }, hint),
        r('label', { className: 'gac-label' }, t('范围自适应', 'Adaptive range'),
          r('input', { type: 'checkbox', className: 'gac-adaptive', checked: rule.adaptive, disabled: busy,
            onChange: e => patch(rule.id, { adaptive: e.target.checked }) })),
        r('div', { className: 'gac-fields' },
          r('div', { className: 'gac-field' },
            r('label', { className: 'gac-label', htmlFor: `gac-w-${rule.id}` },
              rule.adaptive ? t('最小窗口', 'Minimum window') : t('上下文窗口', 'Context window'),
              sizeOk ? r('span', { className: 'gac-value' }, compact(size)) : null),
            r('input', {
              id: `gac-w-${rule.id}`, className: 'gac-input gac-number' + (problem.window ? ' gac-invalid' : ''),
              type: 'text', inputMode: 'numeric', value: rule.window, disabled: busy, 'aria-invalid': !!problem.window,
              onChange: event => patch(rule.id, { window: event.target.value.replace(/[^\d]/g, '').slice(0, 8) }),
            }),
            r('div', { className: 'gac-presets' }, presets.filter(n => n >= lo && n <= hi).map(n =>
              r('button', { key: n, type: 'button', disabled: busy,
                className: 'gac-preset' + (size === n ? ' gac-on' : ''), 'aria-pressed': size === n,
                onClick: () => patch(rule.id, { window: String(n) }) }, compact(n)))),
            problem.window ? r('p', { className: 'gac-hint gac-bad' }, problem.window) : null),
          rule.adaptive ? r('div', { className: 'gac-field' },
            r('label', { className: 'gac-label', htmlFor: `gac-high-${rule.id}` }, t('最大窗口', 'Maximum window')),
            r('input', { className: 'gac-input gac-high', id: `gac-high-${rule.id}`, inputMode: 'numeric',
              value: rule.high, disabled: busy, onChange: e => patch(rule.id, { high: e.target.value }) }),
            r('p', { className: 'gac-hint' }, t('自动调整裁剪保留比例。容量保护可低于下限。',
              'Automatic retention. Capacity safety can override the minimum.')),
            r('label', { className: 'gac-label' }, t('成本优化', 'Cost optimization'),
              r('input', { type: 'checkbox', className: 'gac-economy', checked: rule.economy, disabled: busy,
                onChange: e => patch(rule.id, { economy: e.target.checked }) })),
            rule.economy && r('label', { className: 'gac-hint' },
              t('缓存读取价 ÷ 普通输入价（%）', 'Cache read / regular input price (%)'),
              r('input', { className: 'gac-input gac-price', inputMode: 'numeric', value: rule.price, disabled: busy,
                onChange: e => patch(rule.id, { price: e.target.value }) }),
              t('请按实际价格填写。仅估算未来三轮输入，不含写入费。', 'Check pricing. Estimates three calls, excluding cache writes.')),
            problem.range && r('p', { className: 'gac-hint gac-bad' }, problem.range)) :
          r('div', { className: 'gac-field' },
            r('label', { className: 'gac-label', htmlFor: `gac-k-${rule.id}` },
              t('裁剪后保留', 'Keep after trim'),
              r('span', { className: 'gac-value' }, `${rule.keep}%`)),
            r('input', {
              id: `gac-k-${rule.id}`, className: 'gac-range', type: 'range', disabled: busy,
              min: meta.keep[0], max: meta.keep[1], step: 5, value: rule.keep,
              style: { '--gac-pos': `${(rule.keep - meta.keep[0]) / (meta.keep[1] - meta.keep[0]) * 100}%` },
              onChange: event => patch(rule.id, { keep: Number(event.target.value) }),
            }),
            r('p', { className: 'gac-hint' }, sizeOk
              ? t(`历史超过窗口时，裁剪到约 ${compact(Math.round(size * rule.keep / 100))}`,
                  `When history exceeds the window, trim to about ${compact(Math.round(size * rule.keep / 100))}`)
              : ' '))));
    };

    return r(SettingsPanel, {
      api, label: t('上下文手动规则', 'Context rules'), icon: 'cpu', order: 60, className: 'gac-settings', onOpen: load,
    },
      r('div', { className: 'dialog-head gac-head' },
        r('div', null,
          r('h2', { className: 'gac-title' }, t('上下文手动规则', 'Manual context rules')),
          r('p', { className: 'gac-sub' }, t(
            '按模型 ID 匹配，未命中时兼容旧配置键。可固定窗口与保留比例，或设定动态范围；其余模型仍由插件自适应。',
            'Match model IDs first, then legacy configuration keys. Choose a fixed window and keep rate or an adaptive range; the rest stay adaptive.')))),
      r('div', { className: 'dialog-content gac-body' },
        r('datalist', { id: listId }, [...suggestions].map(([model, name]) =>
          r('option', { key: model, value: model }, name !== model ? name : undefined))),
        phase === 'failed' ? r('div', { className: 'gac-empty' },
          r('p', { className: 'gac-bad' }, note?.text),
          r('button', { type: 'button', className: 'gac-btn', onClick: load }, t('重试', 'Retry')))
        : phase === 'loading' && !rules.length ? r('div', { className: 'gac-empty' }, t('加载中…', 'Loading…'))
        : r(React.Fragment, null,
          rules.length ? r('ol', { className: 'gac-rules' }, rules.map(card))
            : r('div', { className: 'gac-empty' },
              r('strong', null, t('还没有手动规则', 'No manual rules yet')),
              r('p', null, t('所有模型都在自适应模式下运行。添加一条规则，为某个或某类模型固定窗口。',
                'Every model runs adaptively. Add a rule to pin the window for a model or a family of models.'))),
          r('button', { type: 'button', className: 'gac-btn gac-add', disabled: busy || rules.length >= meta.max, onClick: add },
            t('＋ 添加规则', '+ Add rule')),
          r('p', { className: 'gac-foot' }, t(
            '匹配顺序：模型 ID 完全相同的规则优先，其次按列表顺序取第一条命中的通配规则。* 匹配任意多个字符，? 匹配一个字符，不区分大小写。',
            'Precedence: an exact model ID wins, then the first matching wildcard rule in list order. * matches any run of characters, ? matches one; case-insensitive.')))),
      r('div', { className: 'gac-bar' },
        r('span', { className: 'gac-note' + (note ? ` gac-${note.kind}` : ''), role: 'status' },
          phase !== 'failed' && note ? note.text : dirty ? t('有未保存的修改', 'Unsaved changes') : ''),
        r('button', { type: 'button', className: 'gac-btn', disabled: busy || !dirty,
          onClick: () => { dirtyRef.current = false; setDirty(false); load(); } }, t('撤销修改', 'Discard')),
        r('button', { type: 'button', className: 'gac-btn gac-primary', disabled: busy || !dirty || invalid, onClick: save },
          phase === 'saving' ? t('保存中…', 'Saving…') : t('保存', 'Save'))));
  }

  window.GAH.define(name, api => {
    const { el, h } = api;
    const ring = el('span', 'gac-ring');
    ring.setAttribute('aria-hidden', 'true');
    const size = el('span', 'gac-size');
    const usage = el('span', 'gac-usage');
    const button = api.slot('composer', h('button', {
      type: 'button', class: 'gac-indicator', 'aria-expanded': 'false', 'aria-controls': 'gac-panel',
    }, ring, size, usage));
    const row = (label, field) => [el('dt', '', label), field];
    const [budget, load, original, limit] = Array.from({ length: 4 }, () => el('dd'));
    const reason = el('p', 'gac-reason');
    const panel = h('section', { id: 'gac-panel', popover: 'auto', 'aria-label': title },
      h('strong', {}, title),
      h('dl', {}, row(t('本轮预算', 'Current budget'), budget),
        row(t('估算占用', 'Estimated usage'), load),
        row(t('原始窗口', 'Original window'), original),
        row(t('窗口上限', 'Window ceiling'), limit)),
      reason,
      h('small', {}, t('按 GA 裁剪前的历史估算，并非实际计费 token。',
        'Estimated from history before GA trims it. Not billed tokens.')));
    document.body.append(panel);
    api.cleanup(() => panel.remove());
    button.setAttribute('popovertarget', panel.id);

    function position() {
      if (!panel.matches(':popover-open')) return;
      const rect = button.getBoundingClientRect();
      const left = Math.min(rect.left, document.documentElement.clientWidth - panel.offsetWidth - 10);
      panel.style.left = `${Math.max(10, left)}px`;
      panel.style.top = `${Math.max(10, rect.top - panel.offsetHeight - 8)}px`;
    }
    api.listen(panel, 'toggle', () => {
      button.setAttribute('aria-expanded', String(panel.matches(':popover-open')));
      position();
    });
    api.listen(window, 'resize', position);

    let current;
    function display(value) {
      if (value === current) return;
      if (value?.session_id !== current?.session_id || value?.run_id !== current?.run_id) {
        if (panel.matches(':popover-open')) panel.hidePopover();
      }
      current = value;
      button.hidden = !value;
      if (!value) return;
      const { window: win, cost, reason: why } = value;
      const ratio = cost / (3 * win);
      const percent = `${Math.round(ratio * 100)}%`;
      const capped = win === value.limit && (why === 'pressure' || why === 'tools');
      const detail = reasons[why] + (capped ? t('，已达上限', ', at limit') : '');
      ring.style.setProperty('--gac-fill', `${Math.min(1, ratio) * 100}%`);
      button.classList.toggle('gac-full', ratio >= 1);
      size.textContent = short(win);
      usage.textContent = percent;
      budget.textContent = number.format(win);
      load.textContent = `≈ ${number.format(Math.ceil(cost / 3))} (${percent})`;
      original.textContent = number.format(value.original);
      limit.textContent = number.format(value.limit);
      reason.textContent = detail;
      button.title = `${title} ${budget.textContent} · ${t('估算占用', 'Estimated usage')} ${percent} · ${detail}`;
      button.setAttribute('aria-label', button.title);
      position();
    }
    button.hidden = true;
    function refresh() {
      const state = api.state();
      const rid = state.run_id || state.messages?.at(-1)?.run_id;
      const matches = item => rid && item?.run_id === rid && item.session_id === state.session_id;
      // A snapshot may predate the latest live event for this run.
      const saved = state[name];
      const live = matches(current) ? current : undefined;
      display(matches(saved) && (!live || saved.seq > live.seq) ? saved : live);
    }
    api.onHost('state', refresh);
    api.onHost('run.event', event => {
      if (event.name !== `plugin.${name}.budget`) return;
      const { session_id, run_id, seq, data } = event;
      const state = api.state();
      if (!run_id || state.session_id !== session_id || state.run_id !== run_id) return;
      if (current?.run_id === run_id && current.session_id === session_id && seq <= current.seq) return;
      if (!data || !Object.hasOwn(reasons, data.reason) ||
          ![data.original, data.window, data.limit, data.cost].every(Number.isSafeInteger) ||
          data.original <= 0 || data.window <= 0 || data.window > data.limit || data.cost < 0) return;
      display({ ...data, session_id, run_id, seq });
    });
    refresh();
    api.mount('overlay', window.GAH.React.createElement(Rules, { api }));
  });
})();
