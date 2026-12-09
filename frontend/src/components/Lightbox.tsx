import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { KeyboardEvent, MouseEvent } from 'react';
import { createPortal } from 'react-dom';
import { T } from '../i18n';
import { Icon } from '../plugin-kit';

export interface LightboxImage { url: string; name: string; download?: boolean }

/** In-window image preview (#16): a modal <dialog> over the current page instead of a new
 * browser/desktop window. Esc or a click on the dimmed backdrop closes it; ←/→ and the side
 * buttons step through the images of one message. Key presses never reach the page behind. */
export function Lightbox({ images, start = 0, onClose }: { images: LightboxImage[]; start?: number; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [index, setIndex] = useState(() => Math.min(Math.max(start, 0), Math.max(images.length - 1, 0)));
  const [failed, setFailed] = useState(false);
  const count = images.length;
  const image = images[index];
  const many = count > 1;
  useLayoutEffect(() => {
    const node = ref.current;
    const opener = document.activeElement as HTMLElement | null;
    if (node && !node.open) node.showModal();
    node?.querySelector<HTMLElement>('.gah-lightbox-close')?.focus();
    return () => { node?.close(); if (opener?.isConnected) opener.focus({ preventScroll: true }); };
  }, []);
  useEffect(() => setFailed(false), [index]);
  if (!image) return null;
  const step = (delta: number) => setIndex(i => (i + delta + count) % count);
  const onKeyDown = (event: KeyboardEvent<HTMLDialogElement>) => {
    event.stopPropagation();
    if (event.key === 'Escape') { event.preventDefault(); onClose(); }
    else if (many && event.key === 'ArrowLeft') { event.preventDefault(); step(-1); }
    else if (many && event.key === 'ArrowRight') { event.preventDefault(); step(1); }
  };
  // Only the backdrop itself (the dialog box or the stage around the picture) closes.
  const onClick = (event: MouseEvent<HTMLElement>) => {
    const target = event.target as HTMLElement;
    if (target === event.currentTarget || target.classList.contains('gah-lightbox-stage')) onClose();
  };
  const label = T('\u56fe\u7247\u9884\u89c8', 'Image preview');
  return createPortal(<dialog ref={ref} className="gah-lightbox" aria-label={`${label}: ${image.name}`} aria-modal="true"
      onKeyDown={onKeyDown} onKeyUp={event => event.stopPropagation()} onClick={onClick}
      onCancel={event => { event.preventDefault(); onClose(); }}>
    <div className="gah-lightbox-bar">
      <span className="gah-lightbox-title" title={image.name}>{image.name}</span>
      {many && <span className="gah-lightbox-count" aria-live="polite">{index + 1} / {count}</span>}
      {image.download !== false && <a className="gah-icon-btn gah-lightbox-download" href={image.url} download={image.name}
        aria-label={T('\u4e0b\u8f7d', 'Download')} title={T('\u4e0b\u8f7d', 'Download')}><Icon name="download" /></a>}
      <a className="gah-icon-btn gah-lightbox-external" href={image.url} target="_blank" rel="noreferrer"
        aria-label={T('\u5728\u65b0\u7a97\u53e3\u6253\u5f00', 'Open in new window')} title={T('\u5728\u65b0\u7a97\u53e3\u6253\u5f00', 'Open in new window')}><Icon name="external" /></a>
      <button type="button" className="gah-icon-btn gah-lightbox-close" onClick={onClose}
        aria-label={T('\u5173\u95ed', 'Close')} title={T('\u5173\u95ed (Esc)', 'Close (Esc)')}><Icon name="x" /></button>
    </div>
    <div className="gah-lightbox-stage">
      {failed
        ? <div className="gah-lightbox-error" role="alert">{T('\u56fe\u7247\u65e0\u6cd5\u52a0\u8f7d', 'The image could not be loaded')}<small>{image.name}</small></div>
        : <img key={image.url} className="gah-lightbox-img" src={image.url} alt={image.name} onError={() => setFailed(true)} />}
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
