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
        // Mirror case for the opening side: 把**「标题」**写 — a letter before
        // ** and CJK opening punctuation after it. Marked reads the opening
        // from src, so relax via prevChar (only consulted for flanking checks).
        const opening = /^\*\*(?!\*)[（［｛〈《「『【〔〖〘〚‘“]/u.test(src)
          && /^[\p{L}\p{N}]$/u.test(prevChar || '');
        if (relaxed === mask && !opening) return false;
        // Keep Marked's delimiter balancing, nesting and original source slices.
        return window.marked.Tokenizer.prototype.emStrong.call(
          this, src, relaxed, opening ? ' ' : prevChar) || false;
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
  async function imageToPngBlob(source) {
    const img = source instanceof HTMLImageElement ? source : null;
    const src = img ? (img.currentSrc || img.src) : String(source || '');
    if (!src) throw new Error('No image source');
    const draw = el => new Promise((resolve, reject) => {
      const w = el.naturalWidth || el.width, h = el.naturalHeight || el.height;
      if (!w || !h) { reject(new Error('Image has no dimensions')); return; }
      const canvas = document.createElement('canvas');
      canvas.width = w; canvas.height = h;
      const ctx = canvas.getContext('2d');
      if (!ctx) { reject(new Error('Canvas unavailable')); return; }
      ctx.drawImage(el, 0, 0, w, h);
      canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('PNG encode failed')), 'image/png');
    });
    if (img && img.complete && img.naturalWidth) {
      try { return await draw(img); } catch (_) { /* fall through to fetch */ }
    }
    const res = await fetch(src, { credentials: 'same-origin' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const blob = await res.blob();
    if (blob.type === 'image/png') return blob;
    const objUrl = URL.createObjectURL(blob);
    try {
      const loaded = await new Promise((resolve, reject) => {
        const el = new Image();
        el.onload = () => resolve(el);
        el.onerror = () => reject(new Error('Image decode failed'));
        el.src = objUrl;
      });
      return await draw(loaded);
    } finally {
      URL.revokeObjectURL(objUrl);
    }
  }
  async function copyImage(source) {
    if (!navigator.clipboard || typeof navigator.clipboard.write !== 'function' || typeof window.ClipboardItem !== 'function') {
      throw new Error('Clipboard image API unavailable');
    }
    const pngPromise = imageToPngBlob(source);
    try {
      await navigator.clipboard.write([new window.ClipboardItem({ 'image/png': pngPromise })]);
    } catch (_) {
      const blob = await pngPromise;
      await navigator.clipboard.write([new window.ClipboardItem({ 'image/png': blob })]);
    }
  }
  // Legacy Tauri shells hijack right-click on /api/file <img> into a file-only menu without
  // "Copy image". Stopping propagation on document.body (bubble) lets WebView2's native image
  // menu open without cancelling defaultPrevented behavior.
  const guardImageMenu = event => {
    if (event.defaultPrevented || !window.gahDesktop || !window.gahDesktop.fileMenu) return;
    if (event.target instanceof Element && event.target.closest('img')) event.stopPropagation();
  };
  if (document.body) document.body.addEventListener('contextmenu', guardImageMenu);
  else document.addEventListener('DOMContentLoaded', () => document.body && document.body.addEventListener('contextmenu', guardImageMenu), { once: true });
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
      'rb', 'php', 'sh', 'bat', 'cmd', 'ps1', 'css', 'scss', 'html', 'htm', 'vue', 'svelte', 'json', 'jsonc', 'toml',
      'yaml', 'yml', 'xml', 'sql', 'swift', 'lua', 'ini', 'cfg', 'env'],
    doc: ['md', 'markdown', 'mdx', 'txt', 'rst', 'log', 'csv', 'tsv', 'pdf',
      'docx', 'docm', 'dotx', 'dotm', 'doc', 'xlsx', 'xlsm', 'xltx', 'xltm', 'xls', 'pptx', 'pptm', 'ppsx', 'potx', 'ppt',
      'odt', 'ods', 'odp', 'rtf'],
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
  const isHtmlPath = path => /\.html?$/i.test(String(path || ''));
  const isMarkdownPath = path => /\.(md|markdown|mdx)$/i.test(String(path || ''));
  function dirOf(path) {
    const clean = String(path || '').replace(/[\\/]+$/, '');
    const idx = Math.max(clean.lastIndexOf('/'), clean.lastIndexOf('\\'));
    if (idx < 0) return '';
    if (idx === 0) return '/';
    if (idx === 2 && /^[A-Za-z]:/.test(clean)) return clean.slice(0, 3);
    return clean.slice(0, idx);
  }
  function resolveRelPath(baseDir, rel) {
    if (!baseDir || !rel) return rel;
    if (/^(?:[A-Za-z]:[\\/]|\/|~)/.test(rel)) return rel;
    const baseNorm = String(baseDir).replace(/\\/g, '/').replace(/\/+$/, '');
    let prefix = '', rest = baseNorm;
    if (/^[A-Za-z]:/.test(baseNorm)) { prefix = baseNorm.slice(0, 2); rest = baseNorm.slice(2); }
    else if (baseNorm.startsWith('/')) { prefix = '/'; rest = baseNorm.slice(1); }
    const stack = rest.split('/').filter(Boolean);
    for (const seg of String(rel).replace(/\\/g, '/').split('/')) {
      if (!seg || seg === '.') continue;
      if (seg === '..') { if (stack.length) stack.pop(); }
      else stack.push(seg);
    }
    if (prefix === '/') return '/' + stack.join('/');
    if (prefix) return prefix + '/' + stack.join('/');
    return stack.join('/');
  }
  function slugifyHeading(text) {
    return String(text || '').trim().toLowerCase()
      .replace(/\s+/g, '-')
      .replace(/[^\p{L}\p{N}_-]+/gu, '')
      .replace(/-+/g, '-')
      .replace(/^-|-$/g, '');
  }
  function fmtBytes(n) {
    if (!(n >= 0)) return '';
    return n >= (1 << 20) ? (n / (1 << 20)).toFixed(1) + ' MB' : n >= 1024 ? (n / 1024).toFixed(1) + ' KB' : n + ' B';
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
    if (opts.site) query.set('site', '1');
    return 'api/file?' + query;
  }
  // Click handling is a plugin hook: the newest opener that returns true wins, else open in-window preview or new tab.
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
    if (isHtmlPath(ref.path) || isMarkdownPath(ref.path)) { openDocViewer(ref); return true; }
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
  function openLightbox(src, name, path, kind, items, start) {
    if (!src) return;
    hidePreview();
    if (!lightbox) lightbox = createLightbox();
    const list = Array.isArray(items) && items.length ? items
      : [{ src, name: name || '', path: path || '', kind: kind === 'video' ? 'video' : 'image' }];
    lightbox.show(list, typeof start === 'number' ? start : 0);
  }
  const lbIcons = {
    copy: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="5" y="5" width="8" height="9" rx="1.5" stroke="currentColor" stroke-width="1.3"/><path d="M10 5V3a1 1 0 0 0-1-1H3a1 1 0 0 0-1 1v7a1 1 0 0 0 1 1h2" stroke="currentColor" stroke-width="1.3"/></svg>',
    check: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M3.2 8.5 6.5 11.8 13 4.8" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    download: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8 2.5v8M5 7.8 8 10.8l3-3M3 13.2h10" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    folder: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M2 4.5A1.5 1.5 0 0 1 3.5 3h2.7l1.3 1.5h5A1.5 1.5 0 0 1 14 6v6a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 2 12V4.5Z" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/></svg>',
    refresh: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M13 8a5 5 0 1 1-1.4-3.5L13 6M13 2.5V6H9.5" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    external: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M9.5 2.5h4v4M7 9l6.5-6.5M12 8.5v4a1 1 0 0 1-1 1H3.5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h4" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    maximize: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M10 2.5h3.5V6M6 13.5H2.5V10M13.5 2.5 9.2 6.8M2.5 13.5l4.3-4.3" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    minimize: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M6 10H2.5v3.5M10 6h3.5V2.5M9.2 6.8l4.3-4.3M6.8 9.2l-4.3 4.3" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    close: '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>',
  };
  let docViewer;
  function openDocViewer(refOrPath, opts = {}) {
    const ref = typeof refOrPath === 'string' ? fileRef(refOrPath) : refOrPath;
    if (!ref || !ref.path) return;
    hidePreview();
    if (!docViewer) docViewer = createDocViewer();
    docViewer.show(ref, opts);
  }
  function createDocViewer() {
    const DOC_SANDBOX = 'allow-scripts allow-forms allow-modals allow-popups allow-downloads';
    const root = make('div', 'md-docview');
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    const card = make('div', 'md-docview-card');
    const bar = make('div', 'md-docview-bar');
    const backBtn = make('button', 'md-docview-btn md-docview-back');
    backBtn.type = 'button'; backBtn.textContent = '\u2190';
    backBtn.title = T('\u8fd4\u56de\u4e0a\u4e00\u4e2a\u6587\u6863', 'Back to previous document');
    backBtn.setAttribute('aria-label', backBtn.title);
    backBtn.hidden = true;
    const titleBtn = make('button', 'md-docview-title');
    titleBtn.type = 'button';
    const meta = make('span', 'md-docview-meta');
    const spacer = make('span', 'md-docview-spacer');
    const pill = (cls, text, title) => {
      const b = make('button', 'md-docview-pill ' + cls, text);
      b.type = 'button';
      if (title) { b.title = title; b.setAttribute('aria-label', title); }
      return b;
    };
    const iconBtn = (cls, svg, label) => {
      const b = make('button', 'md-docview-btn ' + cls);
      b.type = 'button'; b.innerHTML = svg; b.title = label; b.setAttribute('aria-label', label);
      return b;
    };
    const tocBtn = pill('md-docview-toc-btn', T('\u76ee\u5f55', 'TOC'), T('\u663e\u793a/\u9690\u85cf\u76ee\u5f55', 'Toggle table of contents'));
    tocBtn.hidden = true;
    const modeBtn = pill('md-docview-mode', T('\u6e90\u7801', 'Source'), T('\u5207\u6362\u9884\u89c8 / \u6e90\u7801', 'Toggle preview / source'));
    const reloadBtn = iconBtn('md-docview-reload', lbIcons.refresh, T('\u5237\u65b0', 'Reload'));
    const copyBtn = iconBtn('md-docview-copy', lbIcons.copy, T('\u590d\u5236\u5185\u5bb9', 'Copy content'));
    const downloadLink = make('a', 'md-docview-btn md-docview-download');
    downloadLink.innerHTML = lbIcons.download;
    downloadLink.title = T('\u4e0b\u8f7d', 'Download');
    downloadLink.setAttribute('aria-label', downloadLink.title);
    const wbBtn = pill('md-docview-workbench', T('\u5de5\u4f5c\u53f0', 'Workbench'), T('\u5728\u53f3\u4fa7\u5de5\u4f5c\u53f0\u6253\u5f00 / \u7f16\u8f91', 'Open / edit in workbench'));
    wbBtn.hidden = true;
    const folderBtn = iconBtn('md-docview-folder', lbIcons.folder, T('\u6587\u4ef6\u64cd\u4f5c\uff08\u5728\u6587\u4ef6\u5939\u4e2d\u663e\u793a / \u6253\u5f00 / \u590d\u5236\u8def\u5f84\uff09', 'File actions (Show in folder / Open / Copy path)'));
    folderBtn.hidden = true;
    const externalLink = make('a', 'md-docview-btn md-docview-external');
    externalLink.innerHTML = lbIcons.external;
    externalLink.target = '_blank'; externalLink.rel = 'noopener noreferrer';
    externalLink.title = T('\u5728\u65b0\u7a97\u53e3\u6253\u5f00\u6e32\u67d3\u9875', 'Open rendered page in new window');
    externalLink.setAttribute('aria-label', externalLink.title);
    externalLink.hidden = true;
    const fullBtn = iconBtn('md-docview-full', lbIcons.maximize, T('\u5168\u5c4f', 'Fullscreen'));
    const closeBtn = iconBtn('md-docview-close', lbIcons.close, T('\u5173\u95ed (Esc)', 'Close (Esc)'));
    bar.append(backBtn, titleBtn, meta, spacer, tocBtn, modeBtn, reloadBtn, copyBtn, downloadLink, wbBtn, folderBtn, externalLink, fullBtn, closeBtn);

    const body = make('div', 'md-docview-body');
    const toc = make('nav', 'md-docview-toc');
    toc.setAttribute('aria-label', T('\u6587\u6863\u76ee\u5f55', 'Table of contents'));
    toc.hidden = true;
    const main = make('div', 'md-docview-main');
    body.append(toc, main);
    card.append(bar, body);
    root.append(card);

    let seq = 0, stack = [], current = null, lastFocus = null;
    let mode = 'markdown', showSource = false, tocOpen = false, fullscreen = false;
    let absPath = '', siteUrl = '', rawText = null, fileSize = 0;
    let copyTimer = null, titleTimer = null;

    const updateFull = () => {
      root.classList.toggle('fullscreen', fullscreen);
      fullBtn.innerHTML = fullscreen ? lbIcons.minimize : lbIcons.maximize;
      const lbl = fullscreen ? T('\u9000\u51fa\u5168\u5c4f', 'Exit fullscreen') : T('\u5168\u5c4f', 'Fullscreen');
      fullBtn.title = lbl; fullBtn.setAttribute('aria-label', lbl);
    };
    const updateToc = () => {
      const hasToc = mode === 'markdown' && !showSource && toc.childElementCount >= 2;
      tocBtn.hidden = !hasToc;
      tocBtn.classList.toggle('on', hasToc && tocOpen);
      tocBtn.setAttribute('aria-pressed', String(hasToc && tocOpen));
      toc.hidden = !(hasToc && tocOpen);
    };
    const updateModeBtn = () => {
      modeBtn.textContent = showSource ? T('\u9884\u89c8', 'Preview') : T('\u6e90\u7801', 'Source');
      modeBtn.classList.toggle('on', showSource);
      modeBtn.setAttribute('aria-pressed', String(showSource));
    };
    const close = () => {
      root.remove();
      document.removeEventListener('keydown', onKey, true);
      document.documentElement.classList.remove('md-docview-open');
      stack = [];
      if (lastFocus && lastFocus.focus) lastFocus.focus();
    };
    const onKey = event => {
      if (document.querySelector('.md-lightbox')) return;
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
    };
    const renderBody = async (forceReload = false) => {
      const token = ++seq;
      updateModeBtn();
      main.replaceChildren(make('div', 'md-docview-note', T('\u52a0\u8f7d\u4e2d\u2026', 'Loading\u2026')));
      toc.replaceChildren();
      updateToc();
      try {
        if (mode === 'html') {
          if (!siteUrl || forceReload) {
            const res = await fetch(fileURL(current.path, { site: true }), { credentials: 'same-origin' });
            const info = await res.json().catch(() => ({}));
            if (token !== seq) return;
            if (!res.ok || !info.url) throw new Error(info.error || `HTTP ${res.status}`);
            siteUrl = info.url;
            absPath = info.path || absPath || current.path;
            fileSize = Number(info.size || 0);
            meta.textContent = fmtBytes(fileSize);
            titleBtn.title = (absPath || current.path) + ' \u00b7 ' + T('\u70b9\u51fb\u590d\u5236\u8def\u5f84', 'Click to copy path');
            downloadLink.href = fileURL(absPath || current.path, { download: true });
            externalLink.href = siteUrl;
            externalLink.hidden = false;
          }
          if (!showSource) {
            const frame = make('iframe', 'md-docview-frame');
            frame.setAttribute('sandbox', DOC_SANDBOX);
            frame.title = current.name;
            frame.src = forceReload ? siteUrl + (siteUrl.includes('?') ? '&' : '?') + '_r=' + Date.now() : siteUrl;
            main.replaceChildren(frame);
            return;
          }
          if (rawText === null || forceReload) {
            const res = await fetch(fileURL(absPath || current.path), { credentials: 'same-origin', cache: 'no-cache' });
            if (token !== seq) return;
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            rawText = await res.text();
          }
          const pre = make('pre', 'md-docview-code', rawText);
          main.replaceChildren(pre);
          return;
        }
        // Markdown mode
        if (rawText === null || forceReload) {
          const [infoRes, textRes] = await Promise.all([
            fetch(fileURL(current.path, { info: true }), { credentials: 'same-origin', cache: 'no-cache' }),
            fetch(fileURL(current.path), { credentials: 'same-origin', cache: 'no-cache' }),
          ]);
          if (token !== seq) return;
          const info = infoRes.ok ? await infoRes.json().catch(() => null) : null;
          if (!textRes.ok) {
            const err = await textRes.json().catch(() => ({}));
            throw new Error(err.error || `HTTP ${textRes.status}`);
          }
          rawText = await textRes.text();
          if (info && info.path) absPath = info.path;
          fileSize = info && typeof info.size === 'number' ? info.size : rawText.length;
          const lines = rawText ? rawText.replace(/\n$/, '').split('\n').length : 0;
          meta.textContent = `${T(`${lines} \u884c`, `${lines} lines`)} \u00b7 ${fmtBytes(fileSize)}`;
          titleBtn.title = (absPath || current.path) + ' \u00b7 ' + T('\u70b9\u51fb\u590d\u5236\u8def\u5f84', 'Click to copy path');
          downloadLink.href = fileURL(absPath || current.path, { download: true });
        }
        if (showSource) {
          const pre = make('pre', 'md-docview-code', rawText);
          main.replaceChildren(pre);
          updateToc();
          return;
        }
        const article = make('div', 'md-docview-md md');
        setMarkdown(article, rawText, false, { baseDir: dirOf(absPath || current.path) });
        main.replaceChildren(article);
        main.scrollTop = 0;
        // Build clickable TOC from headings (h1-h4).
        const headings = Array.from(article.querySelectorAll('h1, h2, h3, h4'));
        if (headings.length >= 2) {
          const tocHead = make('div', 'md-docview-toc-head', T('\u76ee\u5f55', 'Contents'));
          toc.append(tocHead);
          const minLevel = Math.min(...headings.map(h => Number(h.tagName[1])));
          for (const h of headings) {
            const level = Math.max(0, Number(h.tagName[1]) - minLevel);
            const item = make('button', 'md-docview-toc-item', h.textContent.trim());
            item.type = 'button';
            item.style.paddingLeft = (10 + level * 12) + 'px';
            item.title = h.textContent.trim();
            item.addEventListener('click', () => { h.scrollIntoView({ behavior: 'smooth', block: 'start' }); });
            toc.append(item);
          }
          if (window.innerWidth >= 900) tocOpen = true;
        }
        updateToc();
      } catch (err) {
        if (token !== seq) return;
        main.replaceChildren(make('div', 'md-docview-error', T('\u65e0\u6cd5\u6253\u5f00\u6587\u4ef6\uff1a', 'Cannot open file: ') + (err && err.message ? err.message : String(err))));
      }
    };
    const loadRef = (ref, opts = {}, pushHistory = false) => {
      if (pushHistory && current && current.path !== ref.path) stack.push(current);
      current = ref;
      mode = isHtmlPath(ref.path) ? 'html' : 'markdown';
      showSource = Boolean(opts.source);
      tocOpen = false;
      absPath = ref.path;
      siteUrl = '';
      rawText = null;
      fileSize = 0;
      backBtn.hidden = stack.length === 0;
      titleBtn.textContent = ref.name || ref.path;
      titleBtn.title = ref.path + ' \u00b7 ' + T('\u70b9\u51fb\u590d\u5236\u8def\u5f84', 'Click to copy path');
      meta.textContent = '';
      downloadLink.href = fileURL(ref.path, { download: true });
      downloadLink.download = ref.name || '';
      externalLink.hidden = true;
      folderBtn.hidden = !(window.gahDesktop && window.gahDesktop.fileMenu);
      wbBtn.hidden = !document.querySelector('.gah-sb-toggle');
      root.setAttribute('aria-label', `${mode === 'html' ? T('HTML \u9884\u89c8', 'HTML preview') : T('Markdown \u9605\u8bfb', 'Markdown viewer')}: ${ref.name}`);
      void renderBody(false);
    };

    root.addEventListener('click', event => { if (event.target === root) close(); });
    backBtn.addEventListener('click', () => { const prev = stack.pop(); if (prev) loadRef(prev, {}, false); });
    titleBtn.addEventListener('click', async () => {
      try {
        await copyText(absPath || (current && current.path) || '');
        titleBtn.classList.add('copied');
        clearTimeout(titleTimer);
        titleTimer = setTimeout(() => titleBtn.classList.remove('copied'), 1600);
      } catch (_) {}
    });
    tocBtn.addEventListener('click', () => { tocOpen = !tocOpen; updateToc(); });
    modeBtn.addEventListener('click', () => { showSource = !showSource; void renderBody(false); });
    reloadBtn.addEventListener('click', () => { void renderBody(true); });
    copyBtn.addEventListener('click', async () => {
      if (!current) return;
      copyBtn.disabled = true;
      try {
        if (rawText === null) {
          const res = await fetch(fileURL(absPath || current.path), { credentials: 'same-origin', cache: 'no-cache' });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          rawText = await res.text();
        }
        await copyText(rawText);
        copyBtn.innerHTML = lbIcons.check;
        copyBtn.classList.add('copied');
      } catch (_) { /* clipboard denied */ }
      finally { copyBtn.disabled = false; }
      clearTimeout(copyTimer);
      copyTimer = setTimeout(() => { copyBtn.innerHTML = lbIcons.copy; copyBtn.classList.remove('copied'); }, 1800);
    });
    wbBtn.addEventListener('click', () => {
      const target = absPath || (current && current.path);
      if (!target) return;
      window.dispatchEvent(new CustomEvent('gah:sidebar-open-file', {
        detail: {
          path: target,
          done: ok => { if (ok) close(); else wbBtn.hidden = true; },
        },
      }));
    });
    folderBtn.addEventListener('click', async () => {
      const menu = window.gahDesktop && window.gahDesktop.fileMenu;
      const target = absPath || (current && current.path);
      if (!menu || !target) return;
      try {
        const res = await fetch(fileURL(target, { info: true }), { credentials: 'same-origin' });
        const info = res.ok ? await res.json() : null;
        if (info && info.path) await menu(info.path);
      } catch (_) {}
    });
    fullBtn.addEventListener('click', () => { fullscreen = !fullscreen; updateFull(); });
    closeBtn.addEventListener('click', close);

    return {
      show(ref, opts = {}) {
        const alreadyOpen = root.isConnected;
        if (!alreadyOpen) {
          lastFocus = document.activeElement;
          stack = [];
          fullscreen = Boolean(opts.fullscreen);
          updateFull();
          document.body.append(root);
          document.documentElement.classList.add('md-docview-open');
          document.addEventListener('keydown', onKey, true);
          closeBtn.focus({ preventScroll: true });
        }
        loadRef(ref, opts, alreadyOpen);
      },
    };
  }
  function createLightbox() {
    const root = make('div', 'md-lightbox');
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    const bar = make('div', 'md-lightbox-bar');
    const title = make('span', 'md-lightbox-title');
    const dims = make('span', 'md-lightbox-dims');
    const countLabel = make('span', 'md-lightbox-count');
    const zoomBtn = make('button', 'md-lightbox-zoom');
    zoomBtn.type = 'button';
    zoomBtn.title = T('\u5207\u6362\u9002\u5e94\u7a97\u53e3 / 100%', 'Toggle fit / 100%');
    const button = (label, glyph, fn, cls = '', html = false) => {
      const b = make('button', 'md-lightbox-btn' + (cls ? ' ' + cls : ''));
      b.type = 'button'; b.title = label; b.setAttribute('aria-label', label);
      if (html) b.innerHTML = glyph; else b.textContent = glyph;
      b.addEventListener('click', event => { event.stopPropagation(); fn(); });
      return b;
    };
    const stage = make('div', 'md-lightbox-stage');
    const img = make('img');
    img.draggable = false;
    const video = make('video', 'md-lightbox-video');
    video.controls = true; video.playsInline = true; video.preload = 'metadata';
    const prevBtn = make('button', 'md-lightbox-nav prev');
    prevBtn.type = 'button'; prevBtn.textContent = '\u2039';
    prevBtn.title = T('\u4e0a\u4e00\u5f20 (\u2190)', 'Previous (\u2190)');
    prevBtn.setAttribute('aria-label', T('\u4e0a\u4e00\u5f20', 'Previous image'));
    const nextBtn = make('button', 'md-lightbox-nav next');
    nextBtn.type = 'button'; nextBtn.textContent = '\u203a';
    nextBtn.title = T('\u4e0b\u4e00\u5f20 (\u2192)', 'Next (\u2192)');
    nextBtn.setAttribute('aria-label', T('\u4e0b\u4e00\u5f20', 'Next image'));
    stage.append(img, video, prevBtn, nextBtn);
    let items = [], index = 0, mode = 'image';
    let scale = 1, x = 0, y = 0, fit = 1, src = '', currentPath = '', currentName = '', drag = null, moved = false, lastFocus = null, copyTimer = null;
    const apply = () => {
      img.style.transform = `translate(${x}px, ${y}px) scale(${scale})`;
      zoomBtn.textContent = Math.round(scale * fit * 100) + '%';
      root.classList.toggle('zoomed', scale > 1.001);
    };
    const reset = () => { scale = 1; x = 0; y = 0; apply(); };
    const actualSize = () => {
      if (fit <= 0) return;
      scale = 1 / fit; x = 0; y = 0; apply();
    };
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
    const copyLabel = T('\u590d\u5236\u56fe\u7247 (Ctrl+C)', 'Copy image (Ctrl+C)');
    const copyBtn = button(copyLabel, lbIcons.copy, () => doCopyImage(), 'md-lightbox-copy', true);
    const doCopyImage = async () => {
      if (mode !== 'image' || !src) return;
      copyBtn.disabled = true;
      try {
        await copyImage(img.complete && img.naturalWidth ? img : src);
        copyBtn.innerHTML = lbIcons.check;
        copyBtn.classList.add('copied');
        copyBtn.title = T('\u5df2\u590d\u5236\u56fe\u7247', 'Image copied');
      } catch (_) {
        copyBtn.title = T('\u590d\u5236\u5931\u8d25', 'Copy failed');
      } finally {
        copyBtn.disabled = false;
      }
      clearTimeout(copyTimer);
      copyTimer = setTimeout(() => {
        copyBtn.innerHTML = lbIcons.copy;
        copyBtn.classList.remove('copied');
        copyBtn.title = copyLabel;
      }, 1800);
    };
    const downloadLink = make('a', 'md-lightbox-btn md-lightbox-download');
    downloadLink.innerHTML = lbIcons.download;
    downloadLink.title = T('\u4e0b\u8f7d', 'Download');
    downloadLink.setAttribute('aria-label', T('\u4e0b\u8f7d', 'Download'));
    downloadLink.addEventListener('click', event => event.stopPropagation());
    const desktopMenuBtn = button(T('\u6587\u4ef6\u64cd\u4f5c\uff08\u5728\u6587\u4ef6\u5939\u4e2d\u663e\u793a / \u6253\u5f00 / \u590d\u5236\u8def\u5f84\uff09', 'File actions (Show in folder / Open / Copy path)'), lbIcons.folder, async () => {
      const menu = window.gahDesktop && window.gahDesktop.fileMenu;
      if (!menu || !currentPath) return;
      try {
        const res = await fetch(fileURL(currentPath, { info: true }), { credentials: 'same-origin' });
        const info = res.ok ? await res.json() : null;
        if (info && info.path) await menu(info.path);
      } catch (_) { /* ignore */ }
    }, 'md-lightbox-folder', true);
    const loadItem = nextIndex => {
      index = (nextIndex + items.length) % items.length;
      const item = items[index];
      src = item.src; currentName = item.name || ''; currentPath = item.path || '';
      mode = item.kind === 'video' ? 'video' : 'image';
      const local = localPath(src) || (currentPath && !/^https?:/i.test(currentPath) ? currentPath : '');
      currentPath = local;
      root.classList.toggle('video', mode === 'video');
      root.classList.toggle('many', items.length > 1);
      title.textContent = currentName || currentPath || '';
      title.title = currentPath || currentName || '';
      dims.textContent = '';
      countLabel.textContent = items.length > 1 ? `${index + 1} / ${items.length}` : '';
      downloadLink.href = local ? fileURL(local, { download: true }) : src;
      downloadLink.download = currentName || (local ? fileRef(local).name : '');
      desktopMenuBtn.hidden = !(window.gahDesktop && window.gahDesktop.fileMenu && local);
      if (mode === 'video') {
        img.removeAttribute('src'); reset(); zoomBtn.textContent = '';
        if (video.getAttribute('src') !== src) video.src = src;
        video.play().catch(() => {});
      } else {
        video.pause(); video.removeAttribute('src'); video.load();
        img.style.width = img.style.height = '';
        img.alt = currentName;
        if (img.getAttribute('src') !== src) img.src = src; else img.dispatchEvent(new Event('load'));
      }
    };
    prevBtn.addEventListener('click', event => { event.stopPropagation(); loadItem(index - 1); });
    nextBtn.addEventListener('click', event => { event.stopPropagation(); loadItem(index + 1); });
    zoomBtn.addEventListener('click', event => {
      event.stopPropagation();
      if (Math.abs(scale * fit - 1) < 0.02) reset(); else actualSize();
    });
    const onKey = event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
      else if (items.length > 1 && event.key === 'ArrowLeft') { event.preventDefault(); event.stopPropagation(); loadItem(index - 1); }
      else if (items.length > 1 && event.key === 'ArrowRight') { event.preventDefault(); event.stopPropagation(); loadItem(index + 1); }
      else if (mode === 'video') return;
      else if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'c') {
        const sel = window.getSelection && window.getSelection();
        if (!sel || sel.isCollapsed) { event.preventDefault(); event.stopPropagation(); doCopyImage(); }
      }
      else if (event.key === '+' || event.key === '=') zoomAt(1.25);
      else if (event.key === '-') zoomAt(0.8);
      else if (event.key === '0') reset();
      else if (event.key === '1') actualSize();
    };
    bar.append(title, dims, countLabel, zoomBtn,
      button(T('\u7f29\u5c0f (-)', 'Zoom out (-)'), '\u2212', () => zoomAt(0.8), 'md-lightbox-img-only'),
      button(T('\u653e\u5927 (+)', 'Zoom in (+)'), '+', () => zoomAt(1.25), 'md-lightbox-img-only'),
      button(T('\u9002\u5e94\u7a97\u53e3 (0)', 'Fit (0)'), '\u2922', reset, 'md-lightbox-img-only'),
      copyBtn, downloadLink, desktopMenuBtn,
      button(T('\u65b0\u6807\u7b7e\u9875\u6253\u5f00', 'Open in new tab'), '\u2197', () => window.open(src, '_blank', 'noopener')),
      button(T('\u5173\u95ed (Esc)', 'Close (Esc)'), '\u2715', () => close()));
    root.append(stage, bar);
    img.addEventListener('load', () => {
      const w = img.naturalWidth || 1, h = img.naturalHeight || 1;
      dims.textContent = `${w}\u00d7${h}`;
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
      if (event.button !== 0 || event.target === video || event.target === prevBtn || event.target === nextBtn) return;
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
      if (event.button !== 0 || event.target === video || event.target === prevBtn || event.target === nextBtn) return;
      const wasDrag = moved; drag = null; root.classList.remove('dragging');
      if (wasDrag) return;
      if (event.target === img) { if (scale > 1.001) reset(); else zoomAt(2, event.clientX, event.clientY); }
      else close();
    });
    stage.addEventListener('pointercancel', () => { drag = null; moved = false; root.classList.remove('dragging'); });
    stage.addEventListener('dblclick', event => event.preventDefault());
    return {
      show(list, start) {
        items = list; lastFocus = document.activeElement;
        loadItem(start || 0);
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
    const container = image.closest('.md');
    const siblings = container ? Array.from(container.querySelectorAll('img')).filter(el => (el.currentSrc || el.src) && !el.closest('.md-file-preview')) : [image];
    const items = siblings.map(el => {
      const s = el.currentSrc || el.src;
      const p = localPath(el.getAttribute('src') || '');
      return { src: s, name: el.alt || (p ? fileRef(p).name : ''), path: p || s, kind: 'image' };
    });
    const idx = Math.max(0, siblings.indexOf(image));
    const cur = items[idx];
    openLightbox(cur.src, cur.name, cur.path, 'image', items, idx);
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
  function setMarkdown(node, text, streaming = false, opts = null) {
    text = String(text || '');
    const baseDir = opts && opts.baseDir ? String(opts.baseDir) : '';
    const previous = streams.get(node);
    if (!streaming) streams.delete(node);
    if (node._markdown === text && (node._mdBase || '') === baseDir) return;
    node._markdown = text;
    node._mdBase = baseDir;
    node.classList.add('md');
    node.classList.remove('md-plain');
    try {
      if (parser && window.DOMPurify) {
        if ((streaming || previous) && !baseDir) renderStream(node, text, previous, streaming);
        else node.replaceChildren(markdownFragment(parser.parse(text), opts));
        return;
      }
    } catch (_) { /* Fall back to plain text for the entire reply. */ }
    streams.delete(node);
    node.textContent = text;
    node.classList.add('md-plain');
  }
  function markdownFragment(html, opts = null) {
    let node;
    const baseDir = opts && opts.baseDir ? String(opts.baseDir) : '';
    // DOMPurify treats "E:/x" and "file://" as unsafe schemes and drops them, so rewrite local
    // references to the same-origin file endpoint before its URI check runs.
    const keepLocal = (_node, data) => {
      if (data.attrName !== 'href' && data.attrName !== 'src') return;
      const path = localPath(data.attrValue);
      if (path) data.attrValue = fileURL(baseDir ? resolveRelPath(baseDir, path) : path);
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
    const anchorCounts = new Map();
    node.querySelectorAll('h1, h2, h3, h4, h5, h6').forEach(heading => {
      const base = slugifyHeading(heading.textContent);
      if (!base) return;
      const seen = anchorCounts.get(base) || 0;
      anchorCounts.set(base, seen + 1);
      heading.dataset.anchor = seen ? `${base}-${seen}` : base;
    });
    node.querySelectorAll('a').forEach(link => {
      const raw = link.getAttribute('href') || '';
      if (raw.startsWith('#')) {
        link.classList.add('md-anchor');
        link.addEventListener('click', event => {
          event.preventDefault();
          let target = raw.slice(1);
          try { target = decodeURIComponent(target); } catch (_) {}
          const scope = link.closest('.md') || document;
          const wanted = slugifyHeading(target);
          for (const heading of scope.querySelectorAll('h1, h2, h3, h4, h5, h6')) {
            if (heading.dataset.anchor === target || heading.dataset.anchor === wanted || slugifyHeading(heading.textContent) === wanted) {
              heading.scrollIntoView({ behavior: 'smooth', block: 'start' });
              return;
            }
          }
        });
        return;
      }
      const path = localPath(raw);
      if (path) decorateFileLink(link, baseDir ? resolveRelPath(baseDir, path) : path);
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
  window.GAHFiles = Object.freeze({ ref: fileRef, url: fileURL, localPath, open: openFile, addOpener, preview: openLightbox, previewDoc: openDocViewer, isHtml: isHtmlPath, isMarkdown: isMarkdownPath });
  window.GAHOutput = Object.freeze({ markdown, setMarkdown, copyButton, copyText, copyImage, toolSummary, isAskUser, askUserPayload });
})();
