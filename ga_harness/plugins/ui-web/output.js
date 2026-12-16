/* Local, framework-free Markdown renderer. Model output is always untrusted. */
(() => {
  'use strict';
  const make = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  };
  const escapeHTML = text => String(text).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  })[c]);
  const parser = window.marked && new window.marked.Marked({
    gfm: true, breaks: true,
    renderer: { html: token => escapeHTML(token.text) },
    tokenizer: {
      emStrong(src, maskedSrc, prevChar) {
        if (!src.startsWith('**') || src.startsWith('***')) return false;
        // CommonMark rejects **标签：**正文: punctuation before the closing **
        // cannot touch a letter after it. Relax only CJK closing punctuation.
        // Marked has already masked code, escapes and link destinations. Change
        // only that delimiter-detection mask, never the source or copied text.
        const mask = maskedSrc.slice(-src.length);
        const relaxed = mask.replace(
          /([、。，．；：！？…—）］｝〉》」』】〕〗〙〛’”]\*\*(?!\*))([^\s\p{P}\p{S}])/gu,
          (_, closing, next) => closing + ' '.repeat(next.length)
        );
        if (relaxed === mask) return false;
        // Keep Marked's delimiter balancing, nesting and original source slices.
        return window.marked.Tokenizer.prototype.emStrong.call(this, src, relaxed, prevChar) || false;
      }
    }
  });
  const tags = ['p', 'br', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'strong', 'em',
    'del', 'blockquote', 'ul', 'ol', 'li', 'pre', 'code', 'a', 'img', 'table',
    'thead', 'tbody', 'tr', 'th', 'td', 'input'];
  const icon = '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="5" y="5" width="8" height="9" rx="1.5" stroke="currentColor"/><path d="M10 5V3a1 1 0 0 0-1-1H3a1 1 0 0 0-1 1v7a1 1 0 0 0 1 1h2" stroke="currentColor"/></svg>';
  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try { await navigator.clipboard.writeText(text); return; } catch (_) { /* fallback */ }
    }
    const active = document.activeElement;
    const input = make('textarea');
    input.value = text;
    input.setAttribute('readonly', '');
    Object.assign(input.style, { position: 'fixed', left: '-9999px', top: '0' });
    document.body.append(input);
    input.select();
    const ok = document.execCommand('copy');
    input.remove();
    if (active && active.isConnected) active.focus({ preventScroll: true });
    if (!ok) throw new Error('Clipboard unavailable');
  }
  function copyButton(getText, label = T('\u590d\u5236','Copy')) {
    const button = make('button', 'output-copy');
    button.type = 'button';
    button.title = label;
    button.setAttribute('aria-label', label);
    button.innerHTML = icon;
    const text = make('span', null, label);
    text.setAttribute('aria-live', 'polite');
    button.append(text);
    let timer;
    button.addEventListener('click', async () => {
      button.disabled = true;
      try {
        await copyText(String(getText() || ''));
        text.textContent = T('\u5df2\u590d\u5236','Copied');
        button.classList.add('copied');
      } catch (_) { text.textContent = T('\u590d\u5236\u5931\u8d25','Copy failed'); }
      finally { button.disabled = false; }
      clearTimeout(timer);
      timer = setTimeout(() => { text.textContent = label; button.classList.remove('copied'); }, 2000);
    });
    return button;
  }
  function allowedURL(raw, image) {
    try {
      const url = new URL(raw, document.baseURI);
      return (image ? ['http:', 'https:'] : ['http:', 'https:', 'mailto:', 'tel:']).includes(url.protocol);
    } catch (_) { return false; }
  }
  // ---- local file references: [name](E:/a/b.png), ./src/x.ts, file:///... ----
  const fileKinds = {
    image: ['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp', 'ico', 'avif'],
    code: ['js', 'mjs', 'cjs', 'ts', 'tsx', 'jsx', 'py', 'go', 'rs', 'java', 'kt', 'c', 'h', 'cc', 'cpp', 'hpp', 'cs',
      'rb', 'php', 'sh', 'bat', 'cmd', 'ps1', 'css', 'scss', 'html', 'vue', 'svelte', 'json', 'toml', 'yaml', 'yml',
      'xml', 'sql', 'swift', 'lua', 'ini', 'cfg'],
    doc: ['md', 'markdown', 'mdx', 'txt', 'rst', 'log', 'csv', 'pdf'],
    video: ['mp4', 'webm', 'mov', 'm4v', 'ogv', 'mkv'],
    audio: ['mp3', 'wav', 'ogg', 'oga', 'm4a', 'aac', 'flac', 'opus']
  };
  const fileIcons = {
    video: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="2" y="3" width="12" height="10" rx="2" stroke="currentColor"/><path d="M6.5 5.8v4.4L10.2 8z" fill="currentColor"/></svg>',
    audio: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M6 11.5V4l7-1.5V10" stroke="currentColor" stroke-linejoin="round"/><circle cx="4.5" cy="11.5" r="1.5" stroke="currentColor"/><circle cx="11.5" cy="10" r="1.5" stroke="currentColor"/></svg>',
    image: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="2" y="2.5" width="12" height="11" rx="2" stroke="currentColor"/><circle cx="6" cy="6.5" r="1.2" fill="currentColor"/><path d="m3 12 3.5-3.5 2.5 2.5 1.5-1.5L13 12" stroke="currentColor" stroke-linejoin="round"/></svg>',
    code: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M5.5 4.5 2 8l3.5 3.5M10.5 4.5 14 8l-3.5 3.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    doc: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M4 1.5h5.5L13 5v9a.5.5 0 0 1-.5.5h-8.5A.5.5 0 0 1 3.5 14V2a.5.5 0 0 1 .5-.5Z" stroke="currentColor"/><path d="M6 8h4.5M6 10.5h4.5" stroke="currentColor" stroke-linecap="round"/></svg>',
    file: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M4 1.5h5.5L13 5v9a.5.5 0 0 1-.5.5h-8.5A.5.5 0 0 1 3.5 14V2a.5.5 0 0 1 .5-.5Z" stroke="currentColor"/><path d="M9.5 1.5V5H13" stroke="currentColor"/></svg>'
  };
  function localPath(raw) {
    raw = String(raw || '').trim();
    if (raw.startsWith('api/file?')) return new URLSearchParams(raw.slice(9)).get('path') || '';
    if (!raw || raw.startsWith('#') || raw.startsWith('//')) return '';
    // marked percent-encodes backslashes: "E:\a\b.png" arrives as "E:%5Ca%5Cb.png".
    if (/^[A-Za-z]:%5C/i.test(raw)) { try { raw = decodeURI(raw); } catch (_) { /* keep raw */ } }
    let path = raw;
    if (/^file:/i.test(raw)) {
      try { path = decodeURIComponent(new URL(raw).pathname).replace(/^\/([A-Za-z]:[\\/])/, '$1'); } catch (_) { return ''; }
    } else if (!/^[A-Za-z]:[\\/]/.test(raw) && /^[A-Za-z][A-Za-z0-9+.-]*:/.test(raw)) return '';
    else { try { path = decodeURI(raw); } catch (_) { /* keep raw */ } }
    path = path.replace(/#L\d+(?:-L?\d+)?$/i, '').replace(/[?#].*$/, '');
    return path;
  }
  function fileRef(path) {
    const name = path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || path;
    const dot = name.lastIndexOf('.');
    const ext = dot > 0 ? name.slice(dot + 1).toLowerCase() : '';
    const kind = Object.keys(fileKinds).find(k => fileKinds[k].includes(ext)) || 'file';
    return Object.freeze({ path, name, ext, kind, url: fileURL(path) });
  }
  function fileURL(path, opts = {}) {
    const query = new URLSearchParams({ path });
    if (opts.download) query.set('download', '1');
    if (opts.info) query.set('info', '1');
    return 'api/file?' + query;
  }
  // Click handling is a plugin hook: the newest opener that returns true wins, else open in a new tab.
  const openers = [];
  function addOpener(fn) {
    if (typeof fn !== 'function') throw new TypeError('opener must be a function');
    openers.unshift(fn);
    return () => { const i = openers.indexOf(fn); if (i >= 0) openers.splice(i, 1); };
  }
  async function openFile(ref, event) {
    if (typeof ref === 'string') ref = fileRef(ref);
    for (const fn of openers.slice()) {
      try { if (await fn(ref, event)) return true; } catch (error) { console.error('[GAHFiles opener]', error); }
    }
    if (ref.kind === 'image' || ref.kind === 'video') { openLightbox(ref.url, ref.name, ref.path, ref.kind); return false; }
    window.open(ref.url, '_blank', 'noopener');
    return false;
  }
  function mediaKind(raw) {
    let name = String(raw || '');
    try { if (/^https?:/i.test(name)) name = new URL(name).pathname; } catch (_) {}
    const kind = fileRef(name.split(/[?#]/)[0]).kind;
    return kind === 'video' || kind === 'audio' ? kind : '';
  }
  let lightbox;
  function openLightbox(src, name, path, kind) {
    if (!src) return;
    hidePreview();
    if (!lightbox) lightbox = createLightbox();
    lightbox.show(src, name || '', path || '', kind === 'video' ? 'video' : 'image');
  }
  function createLightbox() {
    const root = make('div', 'md-lightbox');
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    const bar = make('div', 'md-lightbox-bar');
    const title = make('span', 'md-lightbox-title');
    const zoomLabel = make('span', 'md-lightbox-zoom');
    const button = (label, glyph, fn) => {
      const b = make('button', 'md-lightbox-btn');
      b.type = 'button'; b.title = label; b.setAttribute('aria-label', label); b.textContent = glyph;
      b.addEventListener('click', event => { event.stopPropagation(); fn(); });
      return b;
    };
    const stage = make('div', 'md-lightbox-stage');
    const img = make('img');
    img.draggable = false;
    const video = make('video', 'md-lightbox-video');
    video.controls = true; video.playsInline = true; video.preload = 'metadata';
    stage.append(img, video);
    let mode = 'image';
    let scale = 1, x = 0, y = 0, fit = 1, src = '', drag = null, moved = false, lastFocus = null;
    const apply = () => {
      img.style.transform = `translate(${x}px, ${y}px) scale(${scale})`;
      zoomLabel.textContent = Math.round(scale * fit * 100) + '%';
      root.classList.toggle('zoomed', scale > 1.001);
    };
    const reset = () => { scale = 1; x = 0; y = 0; apply(); };
    const zoomAt = (factor, cx, cy) => {
      const next = Math.min(Math.max(scale * factor, 0.2), 20 / fit);
      const box = stage.getBoundingClientRect();
      const ox = (cx ?? box.left + box.width / 2) - (box.left + box.width / 2);
      const oy = (cy ?? box.top + box.height / 2) - (box.top + box.height / 2);
      x = ox - (ox - x) * next / scale; y = oy - (oy - y) * next / scale;
      scale = next; apply();
    };
    const close = () => {
      video.pause();
      root.remove();
      document.removeEventListener('keydown', onKey, true);
      document.documentElement.classList.remove('md-lightbox-open');
      if (lastFocus && lastFocus.focus) lastFocus.focus();
    };
    const onKey = event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
      else if (mode === 'video') return;
      else if (event.key === '+' || event.key === '=') zoomAt(1.25);
      else if (event.key === '-') zoomAt(0.8);
      else if (event.key === '0') reset();
    };
    bar.append(title, zoomLabel,
      button(T('缩小', 'Zoom out'), '\u2212', () => zoomAt(0.8)),
      button(T('放大', 'Zoom in'), '+', () => zoomAt(1.25)),
      button(T('适应窗口', 'Fit'), '\u2922', reset),
      button(T('新标签页打开', 'Open in new tab'), '\u2197', () => window.open(src, '_blank', 'noopener')),
      button(T('关闭 (Esc)', 'Close (Esc)'), '\u2715', () => close()));
    root.append(stage, bar);
    img.addEventListener('load', () => {
      const w = img.naturalWidth || 1, h = img.naturalHeight || 1;
      fit = Math.min(1, (innerWidth - 48) / w, (innerHeight - 96) / h);
      img.style.width = w * fit + 'px'; img.style.height = h * fit + 'px';
      reset();
    });
    stage.addEventListener('wheel', event => {
      if (mode === 'video') return;
      event.preventDefault();
      zoomAt(event.deltaY < 0 ? 1.15 : 1 / 1.15, event.clientX, event.clientY);
    }, { passive: false });
    stage.addEventListener('pointerdown', event => {
      if (event.button !== 0 || event.target === video) return;
      drag = { px: event.clientX, py: event.clientY, x, y }; moved = false;
      stage.setPointerCapture(event.pointerId);
    });
    stage.addEventListener('pointermove', event => {
      if (!drag) return;
      const dx = event.clientX - drag.px, dy = event.clientY - drag.py;
      if (Math.abs(dx) + Math.abs(dy) > 3) moved = true;
      if (moved && scale > 1.001) { x = drag.x + dx; y = drag.y + dy; apply(); root.classList.add('dragging'); }
    });
    stage.addEventListener('pointerup', event => {
      if (event.target === video) return;
      const wasDrag = moved; drag = null; root.classList.remove('dragging');
      if (wasDrag) return;
      if (event.target === img) { if (scale > 1.001) reset(); else zoomAt(2, event.clientX, event.clientY); }
      else close();
    });
    stage.addEventListener('dblclick', event => event.preventDefault());
    return {
      show(nextSrc, name, path, kind) {
        src = nextSrc; lastFocus = document.activeElement; mode = kind || 'image';
        root.classList.toggle('video', mode === 'video');
        title.textContent = name || path || '';
        title.title = path || name || '';
        if (mode === 'video') {
          img.removeAttribute('src'); reset(); zoomLabel.textContent = '';
          if (video.getAttribute('src') !== src) video.src = src;
          video.play().catch(() => {});
        } else {
          video.pause(); video.removeAttribute('src'); video.load();
          img.style.width = img.style.height = '';
          img.alt = name;
          if (img.getAttribute('src') !== src) img.src = src; else img.dispatchEvent(new Event('load'));
        }
        document.body.append(root);
        document.documentElement.classList.add('md-lightbox-open');
        document.addEventListener('keydown', onKey, true);
        root.querySelector('.md-lightbox-btn:last-child').focus({ preventScroll: true });
      },
    };
  }
  document.addEventListener('click', event => {
    const image = event.target && event.target.closest ? event.target.closest('.md img') : null;
    if (!image || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const src = image.currentSrc || image.src;
    if (!src || !image.naturalWidth) return;
    event.preventDefault(); event.stopPropagation();
    const path = localPath(image.getAttribute('src') || '');
    openLightbox(src, image.alt || (path ? fileRef(path).name : ''), path || src);
  });
  let preview;
  function showPreview(link, ref) {
    if (!preview) {
      preview = make('div', 'md-file-preview');
      preview.setAttribute('role', 'tooltip');
      preview.append(make('img'), make('div', 'md-file-preview-name'));
      preview.firstChild.addEventListener('error', () => preview.classList.add('failed'));
    }
    const [img, label] = preview.children;
    preview.classList.remove('failed');
    if (img.getAttribute('src') !== ref.url) img.src = ref.url;
    img.alt = ref.name;
    label.textContent = ref.name;
    document.body.append(preview);
    const box = link.getBoundingClientRect();
    const width = 260, below = box.bottom + 8 + 220 < innerHeight;
    preview.style.left = Math.max(8, Math.min(box.left, innerWidth - width - 8)) + 'px';
    preview.style.top = (below ? box.bottom + 6 : Math.max(8, box.top - 226)) + 'px';
  }
  function hidePreview() { if (preview) preview.remove(); }
  function decorateFileLink(link, path) {
    const ref = fileRef(path);
    const raw = link.getAttribute('href') || '';
    const text = link.textContent.trim();
    if (!text || text === raw || text === path) link.textContent = ref.name;
    const glyph = make('span', 'md-file-icon');
    glyph.innerHTML = fileIcons[ref.kind];
    link.prepend(glyph);
    link.classList.add('md-file', 'md-file-' + ref.kind);
    link.href = ref.url;
    link.title = ref.path;
    link.removeAttribute('target');
    link.addEventListener('click', event => {
      if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      hidePreview();
      openFile(ref, event);
    });
    if (ref.kind === 'image') {
      link.addEventListener('mouseenter', () => showPreview(link, ref));
      link.addEventListener('focus', () => showPreview(link, ref));
      link.addEventListener('mouseleave', hidePreview);
      link.addEventListener('blur', hidePreview);
    }
  }
  // Cache only complete, already sanitized blocks of live replies. Always lex the
  // whole document: a late link definition can change even the first paragraph.
  const streams = new WeakMap();
  function renderStream(node, text, previous, streaming) {
    const tokens = parser.lexer(text);
    let split = tokens.length;
    if (streaming) {
      // Leave the last block mutable, including across blank lines in a list.
      while (split && tokens[split - 1].type === 'space') split--;
      split = Math.max(0, split - 1);
    }
    const keep = previous && previous.end.parentNode === node && previous.count <= split &&
      parser.parser(tokens.slice(0, previous.count)) === previous.html;
    if (keep) {
      while (node.lastChild !== previous.end) node.lastChild.remove();
    } else node.replaceChildren();

    const more = parser.parser(tokens.slice(keep ? previous.count : 0, split));
    if (more) node.append(markdownFragment(more));
    const end = node.lastChild;
    if (split < tokens.length) node.append(markdownFragment(parser.parser(tokens.slice(split))));
    if (streaming && end) {
      streams.set(node, { count: split, end, html: (keep ? previous.html : '') + more });
    } else {
      streams.delete(node);
    }
  }
  function setMarkdown(node, text, streaming = false) {
    text = String(text || '');
    const previous = streams.get(node);
    if (!streaming) streams.delete(node);
    if (node._markdown === text) return;
    node._markdown = text;
    node.classList.add('md');
    node.classList.remove('md-plain');
    try {
      if (parser && window.DOMPurify) {
        if (streaming || previous) renderStream(node, text, previous, streaming);
        else node.replaceChildren(markdownFragment(parser.parse(text)));
        return;
      }
    } catch (_) { /* Fall back to plain text for the entire reply. */ }
    streams.delete(node);
    node.textContent = text;
    node.classList.add('md-plain');
  }
  function markdownFragment(html) {
    let node;
    // DOMPurify treats "E:/x" and "file://" as unsafe schemes and drops them, so rewrite local
    // references to the same-origin file endpoint before its URI check runs.
    const keepLocal = (_node, data) => {
      if (data.attrName !== 'href' && data.attrName !== 'src') return;
      const path = localPath(data.attrValue);
      if (path) data.attrValue = fileURL(path);
    };
    window.DOMPurify.addHook('uponSanitizeAttribute', keepLocal);
    try {
      node = window.DOMPurify.sanitize(html, {
        ALLOWED_TAGS: tags,
        ALLOWED_ATTR: ['href', 'src', 'alt', 'title', 'class', 'align', 'start', 'type', 'checked', 'disabled'],
        ALLOW_DATA_ATTR: false, ALLOW_ARIA_ATTR: false, RETURN_DOM_FRAGMENT: true
      });
    } finally {
      window.DOMPurify.removeHook('uponSanitizeAttribute', keepLocal);
    }
    node.querySelectorAll('a').forEach(link => {
      const raw = link.getAttribute('href') || '';
      const path = localPath(raw);
      if (path) decorateFileLink(link, path);
      else if (!allowedURL(raw, false)) link.removeAttribute('href');
      else { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
    });
    node.querySelectorAll('img').forEach(image => {
      const raw = image.getAttribute('src') || '';
      const path = localPath(raw);
      const media = mediaKind(path || raw);
      if (media && (path || allowedURL(raw, true))) {
        const player = make(media, 'md-' + media);
        player.controls = true; player.preload = 'none';
        if (media === 'video') player.playsInline = true;
        player.src = path ? fileURL(path) : raw;
        player.title = image.title || image.alt || path || raw;
        if (image.alt) player.setAttribute('aria-label', image.alt);
        if (media === 'video') {
          const box = make('span', 'md-video-box');
          const expand = make('button', 'md-video-expand');
          expand.type = 'button'; expand.textContent = '\u2922';
          expand.title = T('放大播放', 'Expand'); expand.setAttribute('aria-label', expand.title);
          expand.addEventListener('click', event => {
            event.preventDefault(); event.stopPropagation(); player.pause();
            openLightbox(player.currentSrc || player.src, image.alt || (path ? fileRef(path).name : raw), path || raw, 'video');
          });
          box.append(player, expand);
          image.replaceWith(box);
        } else image.replaceWith(player);
        return;
      }
      if (!path && !allowedURL(raw, true)) {
        image.replaceWith(document.createTextNode(image.alt));
        return;
      }
      image.loading = 'lazy'; image.decoding = 'async';
      // Without a size, a whole gallery can fit inside the browser's lazy-load margin.
      // Release the estimate before paint, after scroll events for the initial bottom pin.
      image.classList.add('md-img-pending');
      const reveal = () => requestAnimationFrame(() => image.classList.remove('md-img-pending'));
      image.addEventListener('load', reveal, { once: true });
      image.addEventListener('error', reveal, { once: true });
      if (path) { image.src = fileURL(path); image.title = image.title || path; }
      else image.referrerPolicy = 'no-referrer';
    });
    node.querySelectorAll('input').forEach(input => { input.type = 'checkbox'; input.disabled = true; });
    node.querySelectorAll('pre').forEach(pre => {
      const code = pre.querySelector('code');
      if (!code) return;
      const card = make('div', 'md-code');
      const head = make('div', 'md-code-head');
      const lang = Array.from(code.classList).find(c => c.startsWith('language-'));
      head.append(make('span', null, lang ? lang.slice(9) : 'text'), copyButton(() => code.textContent, T('\u590d\u5236\u4ee3\u7801','Copy code')));
      pre.replaceWith(card);
      card.append(head, pre);
    });
    node.querySelectorAll('table').forEach(table => {
      const wrap = make('div', 'md-table');
      wrap.tabIndex = 0;
      wrap.setAttribute('role', 'region');
      wrap.setAttribute('aria-label', T('\u8868\u683c','Table'));
      table.replaceWith(wrap);
      wrap.append(table);
    });
    return node;
  }
  function markdown(text, cls = '') {
    const node = make('div', cls);
    setMarkdown(node, text);
    return node;
  }
  // ask_user returns an interrupt payload, not an ordinary tool receipt.
  const isAskUser = name => String(name || '').split('.').filter(Boolean).pop() === 'ask_user';
  function askPayload(value, depth = 0) {
    if (depth > 6 || value == null) return null;
    if (typeof value === 'string') {
      const source = value.trim();
      try { return askPayload(JSON.parse(source), depth + 1); } catch (_) { /* fenced/verbose JSON */ }
      // Find complete JSON objects without mistaking braces inside quoted questions for delimiters.
      let start = -1, level = 0, quoted = false, escaped = false;
      for (let i = 0; i < source.length; i++) {
        const c = source[i];
        if (start < 0) { if (c === '{') { start = i; level = 1; } continue; }
        if (quoted) {
          if (escaped) escaped = false;
          else if (c === '\\') escaped = true;
          else if (c === '"') quoted = false;
          continue;
        }
        if (c === '"') quoted = true;
        else if (c === '{') level++;
        else if (c === '}' && --level === 0) {
          try {
            const parsed = askPayload(JSON.parse(source.slice(start, i + 1)), depth + 1);
            if (parsed) return parsed;
          } catch (_) { /* Keep looking; plain waiting text is not a structured question. */ }
          start = -1;
        }
      }
      return null;
    }
    if (typeof value !== 'object' || Array.isArray(value)) return null;
    const payload = {};
    if (typeof value.question === 'string' && value.question.trim()) payload.question = value.question;
    if (Array.isArray(value.candidates)) payload.candidates = value.candidates.filter(x => typeof x === 'string' && x.trim());
    if (Object.keys(payload).length) return payload;
    for (const key of ['data', 'result', 'arguments', 'args']) {
      const parsed = askPayload(value[key], depth + 1);
      if (parsed) return parsed;
    }
    return null;
  }
  function askUserPayload(name, args, result) {
    if (!isAskUser(name)) return null;
    const payload = { ...(askPayload(args) || {}), ...(askPayload(result) || {}) };
    return { question: payload.question || '', candidates: payload.candidates || [] };
  }
  // Quiet, semantic tool receipts: details stay in the expandable body.
  function toolSummary(name, value) {
    const tool = String(name || 'tool').split('.').filter(Boolean).pop() || 'tool';
    let args = value;
    if (typeof args === 'string') { try { args = JSON.parse(args); } catch (_) { args = {}; } }
    if (!args || typeof args !== 'object' || Array.isArray(args)) args = {};
    const text = value => typeof value === 'string' || typeof value === 'number' ? String(value) : '';
    const basename = value => text(value).split(/[\\/]/).filter(Boolean).pop() || '';
    const path = text(args.path || args.file);
    let kind = T('\u5de5\u5177', 'Tool'), target = basename(path || args.cwd), detail = path || text(args.cwd);
    if (tool === 'file_read') {
      kind = T('\u8bfb\u53d6', 'Read');
      const start = Number(args.start), count = args.count == null ? 200 : Number(args.count);
      const lines = Number.isSafeInteger(start) && start > 0
        ? ' \u00b7 L' + start + (Number.isSafeInteger(count) && count > 1 ? '\u2013' + (start + count - 1) : '') : '';
      target = basename(path) + lines; detail = path + lines;
    } else if (tool === 'file_patch') kind = T('\u7f16\u8f91', 'Edit');
    else if (tool === 'file_write') kind = T('\u5199\u5165', 'Write');
    else if (tool === 'code_run') {
      kind = T('\u6267\u884c', 'Run');
      const type = text(args.type).toLowerCase();
      target = type === 'powershell' ? 'PowerShell' : type === 'python' || !type ? 'Python' : text(args.type);
      detail = [target, text(args.cwd)].filter(Boolean).join(' \u00b7 ');
    } else if (tool === 'web_scan') {
      kind = T('\u6d4f\u89c8', 'Browse');
      target = args.tabs_only ? T('\u6807\u7b7e\u9875', 'Tabs') : T('\u9875\u9762\u5185\u5bb9', 'Page content'); detail = target;
    } else if (tool === 'web_execute_js') {
      kind = T('\u6d4f\u89c8', 'Browse'); target = detail = 'JavaScript';
    } else if (tool === 'ask_user') {
      kind = T('\u8be2\u95ee', 'Ask'); target = detail = text(args.question) || T('\u7b49\u5f85\u56de\u590d', 'Awaiting reply');
    } else if (!target) target = detail = text(args.query || args.pattern || args.url || args.command);
    return { kind, tool, target, detail };
  }
  window.GAHFiles = Object.freeze({ ref: fileRef, url: fileURL, localPath, open: openFile, addOpener, preview: openLightbox });
  window.GAHOutput = Object.freeze({ markdown, setMarkdown, copyButton, toolSummary, isAskUser, askUserPayload });
})();
