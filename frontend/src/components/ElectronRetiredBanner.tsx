import { useState } from 'react';
import { T } from '../i18n';
import { host } from '../store';

// The Electron shell is retired: installed copies still receive web UI updates, so this is
// how we tell them to move. Tauri exposes the same window.gahDesktop bridge, hence the UA test.
const RELEASES = 'https://github.com/Fwind43/GenericAgent-Harness/releases/latest';

type Bridge = {
  openExternal?: (url: string) => Promise<unknown>;
  updates?: {
    state?: () => Promise<{ migrationEnabled?: boolean }>;
    prepareMigration?: () => Promise<void>;
  };
};

export function ElectronRetiredBanner() {
  const [busy, setBusy] = useState(false);
  const bridge = (window as unknown as { gahDesktop?: Bridge }).gahDesktop;
  if (!bridge || !/\bElectron\//.test(navigator.userAgent)) return null;

  async function migrate() {
    setBusy(true);
    try {
      const updates = bridge?.updates;
      if (updates?.prepareMigration && (await updates.state?.())?.migrationEnabled) await updates.prepareMigration();
      else if (bridge?.openExternal) await bridge.openExternal(RELEASES);
      else window.open(RELEASES, '_blank', 'noopener');
    } catch (error) {
      host.report(error);
    } finally {
      setBusy(false);
    }
  }

  return <div className="gah-retired" role="alert">
    <span>{T('此 Electron 版桌面应用已停止维护，请迁移到 Tauri 版。迁移会保留你的数据。',
      'This Electron desktop app is no longer maintained. Move to the Tauri app; your data is carried over.')}</span>
    <button type="button" className="gah-update-btn" disabled={busy} onClick={() => void migrate()}>{T('迁移到 Tauri…', 'Move to Tauri…')}</button>
  </div>;
}
