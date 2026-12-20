import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { KeyboardEvent, MouseEvent, PointerEvent, WheelEvent } from 'react';
import { createPortal } from 'react-dom';
import { T } from '../i18n';
import { Icon } from '../plugin-kit';

export interface LightboxImage { url: string; name: string; download?: boolean }

/** In-window image preview (#16): a modal <dialog> over the current page instead of a new
 * browser/desktop window. Esc or a click on the dimmed backdrop closes it; ←/→ and the side
 * buttons step through the images of one message; wheel/+/-/0 zoom and drag pans when zoomed;
 * Ctrl/Cmd+C or the copy button copies the image (and native right-click copy works). */
export function Lightbox({ images, start = 0, onClose }: { images: LightboxImage[]; start?: number; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<{ px: number; py: number; x: number; y: number; moved: boolean } | null>(null);
  const copyTimerRef = useRef<number | null>(null);
  const [index, setIndex] = useState(() => Math.min(Math.max(start, 0), Math.max(images.length - 1, 0)));
  const [failed, setFailed] = useState(false);
  const [dims, setDims] = useState<{ w: number; h: number } | null>(null);
  const [view, setView] = useState({ scale: 1, x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const count = images.length;
  const image = images[index];
  const many = count > 1;
  useLayoutEffect(() => {
    const node = ref.current;
    const opener = document.activeElement as HTMLElement | null;
    if (node && !node.open) node.showModal();
    node?.querySelector<HTMLElement>('.gah-lightbox-close')?.focus();
    return () => {
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
      node?.close();
      if (opener?.isConnected) opener.focus({ preventScroll: true });
    };
  }, []);
  useEffect(() => {
    setFailed(false);
    setDims(null);
    setView({ scale: 1, x: 0, y: 0 });
    setCopyState('idle');
    dragRef.current = null;
    setDragging(false);
  }, [index]);
  if (!image) return null;
  const step = (delta: number) => setIndex(i => (i + delta + count) % count);
  const resetZoom = () => setView({ scale: 1, x: 0, y: 0 });
  const zoomAt = (factor: number, cx?: number, cy?: number) => {
    const box = stageRef.current?.getBoundingClientRect();
    setView(prev => {
      const next = Math.min(Math.max(prev.scale * factor, 0.25), 16);
      if (Math.abs(next - 1) < 0.02) return { scale: 1, x: 0, y: 0 };
      if (!box) return { ...prev, scale: next };
      const ox = (cx ?? box.left + box.width / 2) - (box.left + box.width / 2);
      const oy = (cy ?? box.top + box.height / 2) - (box.top + box.height / 2);
      return {
        scale: next,
        x: ox - (ox - prev.x) * next / prev.scale,
        y: oy - (oy - prev.y) * next / prev.scale,
      };
    });
  };
  const copyImg = async () => {
    const fn = window.GAHOutput?.copyImage;
    if (!fn || failed) return;
    try {
      await fn(imgRef.current && imgRef.current.complete && imgRef.current.naturalWidth ? imgRef.current : image.url);
      setCopyState('copied');
    } catch {
      setCopyState('failed');
    }
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
    copyTimerRef.current = window.setTimeout(() => setCopyState('idle'), 1800);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDialogElement>) => {
    event.stopPropagation();
    if (event.key === 'Escape') { event.preventDefault(); onClose(); }
    else if (many && event.key === 'ArrowLeft') { event.preventDefault(); step(-1); }
    else if (many && event.key === 'ArrowRight') { event.preventDefault(); step(1); }
    else if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'c') {
      const sel = window.getSelection?.();
      if (!sel || sel.isCollapsed) { event.preventDefault(); void copyImg(); }
    }
    else if (event.key === '+' || event.key === '=') { event.preventDefault(); zoomAt(1.25); }
    else if (event.key === '-') { event.preventDefault(); zoomAt(0.8); }
    else if (event.key === '0') { event.preventDefault(); resetZoom(); }
  };
  // Only the backdrop itself (the dialog box or the stage around the picture) closes.
  const onClick = (event: MouseEvent<HTMLElement>) => {
    if (dragRef.current?.moved) return;
    const target = event.target as HTMLElement;
    if (target === event.currentTarget || target.classList.contains('gah-lightbox-stage')) onClose();
  };
  const onWheel = (event: WheelEvent<HTMLDivElement>) => {
    if (failed) return;
    event.preventDefault();
    zoomAt(event.deltaY < 0 ? 1.15 : 1 / 1.15, event.clientX, event.clientY);
  };
  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || failed || view.scale <= 1.001) return;
    if ((event.target as HTMLElement) !== imgRef.current) return;
    dragRef.current = { px: event.clientX, py: event.clientY, x: view.x, y: view.y, moved: false };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    const dx = event.clientX - drag.px, dy = event.clientY - drag.py;
    if (Math.abs(dx) + Math.abs(dy) > 3) { drag.moved = true; setDragging(true); }
    if (drag.moved) setView(prev => ({ ...prev, x: drag.x + dx, y: drag.y + dy }));
  };
  const onPointerEnd = () => {
    if (!dragRef.current) return;
    const wasMoved = dragRef.current.moved;
    setDragging(false);
    if (wasMoved) window.setTimeout(() => { dragRef.current = null; }, 0);
    else dragRef.current = null;
  };
  const zoomed = view.scale > 1.001;
  const label = T('\u56fe\u7247\u9884\u89c8', 'Image preview');
  const copyTitle = copyState === 'copied' ? T('\u5df2\u590d\u5236\u56fe\u7247', 'Image copied')
    : copyState === 'failed' ? T('\u590d\u5236\u5931\u8d25', 'Copy failed')
    : T('\u590d\u5236\u56fe\u7247 (Ctrl+C)', 'Copy image (Ctrl+C)');
  return createPortal(<dialog ref={ref} className={'gah-lightbox' + (zoomed ? ' zoomed' : '') + (dragging ? ' dragging' : '')}
      aria-label={`${label}: ${image.name}`} aria-modal="true"
      onKeyDown={onKeyDown} onKeyUp={event => event.stopPropagation()} onClick={onClick}
      onCancel={event => { event.preventDefault(); onClose(); }}>
    <div className="gah-lightbox-bar">
      <span className="gah-lightbox-title" title={image.name}>{image.name}</span>
      {dims && <span className="gah-lightbox-dims">{dims.w}{'\u00d7'}{dims.h}</span>}
      {many && <span className="gah-lightbox-count" aria-live="polite">{index + 1} / {count}</span>}
      {!failed && <>
        <button type="button" className="gah-lightbox-zoom" onClick={resetZoom}
          title={T('\u91cd\u7f6e\u7f29\u653e (0)', 'Reset zoom (0)')}>{Math.round(view.scale * 100)}%</button>
        <button type="button" className="gah-icon-btn gah-lightbox-zoom-out" onClick={() => zoomAt(0.8)}
          aria-label={T('\u7f29\u5c0f', 'Zoom out')} title={T('\u7f29\u5c0f (-)', 'Zoom out (-)')}>{'\u2212'}</button>
        <button type="button" className="gah-icon-btn gah-lightbox-zoom-in" onClick={() => zoomAt(1.25)}
          aria-label={T('\u653e\u5927', 'Zoom in')} title={T('\u653e\u5927 (+)', 'Zoom in (+)')}>+</button>
        <button type="button" className={'gah-icon-btn gah-lightbox-copy' + (copyState === 'copied' ? ' copied' : '')} onClick={() => { void copyImg(); }}
          aria-label={T('\u590d\u5236\u56fe\u7247', 'Copy image')} title={copyTitle}><Icon name={copyState === 'copied' ? 'check' : 'copy'} /></button>
      </>}
      {image.download !== false && <a className="gah-icon-btn gah-lightbox-download" href={image.url} download={image.name}
        aria-label={T('\u4e0b\u8f7d', 'Download')} title={T('\u4e0b\u8f7d', 'Download')}><Icon name="download" /></a>}
      <a className="gah-icon-btn gah-lightbox-external" href={image.url} target="_blank" rel="noreferrer"
        aria-label={T('\u5728\u65b0\u7a97\u53e3\u6253\u5f00', 'Open in new window')} title={T('\u5728\u65b0\u7a97\u53e3\u6253\u5f00', 'Open in new window')}><Icon name="external" /></a>
      <button type="button" className="gah-icon-btn gah-lightbox-close" onClick={onClose}
        aria-label={T('\u5173\u95ed', 'Close')} title={T('\u5173\u95ed (Esc)', 'Close (Esc)')}><Icon name="x" /></button>
    </div>
    <div ref={stageRef} className="gah-lightbox-stage" onWheel={onWheel}
      onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerEnd} onPointerCancel={onPointerEnd}>
      {failed
        ? <div className="gah-lightbox-error" role="alert">{T('\u56fe\u7247\u65e0\u6cd5\u52a0\u8f7d', 'The image could not be loaded')}<small>{image.name}</small></div>
        : <img ref={imgRef} key={image.url} className="gah-lightbox-img" src={image.url} alt={image.name} draggable={false}
            style={view.scale !== 1 || view.x !== 0 || view.y !== 0 ? { transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})` } : undefined}
            onLoad={event => { const el = event.currentTarget; if (el.naturalWidth) setDims({ w: el.naturalWidth, h: el.naturalHeight }); }}
            onDoubleClick={event => { event.stopPropagation(); if (zoomed) resetZoom(); else zoomAt(2, event.clientX, event.clientY); }}
            onError={() => setFailed(true)} />}
    </div>
    {many && <>
      <button type="button" className="gah-icon-btn gah-lightbox-nav prev" onClick={() => step(-1)}
        aria-label={T('\u4e0a\u4e00\u5f20', 'Previous image')} title={T('\u4e0a\u4e00\u5f20 (\u2190)', 'Previous (\u2190)')}><Icon name="chevron-left" /></button>
      <button type="button" className="gah-icon-btn gah-lightbox-nav next" onClick={() => step(1)}
        aria-label={T('\u4e0b\u4e00\u5f20', 'Next image')} title={T('\u4e0b\u4e00\u5f20 (\u2192)', 'Next (\u2192)')}><Icon name="chevron-right" /></button>
    </>}
  </dialog>, document.body);
}

/** True for a plain primary click; modified/middle clicks keep the link's own behaviour. */
export function plainClick(event: MouseEvent) {
  return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
}
