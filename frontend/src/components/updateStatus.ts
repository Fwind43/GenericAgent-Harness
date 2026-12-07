import { T } from '../i18n';

// Pure status helpers for the Updates settings page (kept separate so they can be unit tested).
export type ShellUpdate = { version: string; kind: 'shell' | 'manual'; required: boolean };
export type UpdateStatus = {
  phase: string; kind: string | null; version: string | null; error: string | null;
  shellUpdate?: ShellUpdate | null;
};

// Headline for the status card. `shellInstallable` = the shell exposes installShell().
export function phaseText(s: UpdateStatus, shellInstallable: boolean) {
  switch (s.phase) {
    case 'checking': return T('正在检查更新…', 'Checking for updates…');
    case 'latest': {
      // Code is current; a desktop shell update (if any) is reported via shellUpdate.
      const sh = s.shellUpdate;
      if (sh?.version) return sh.required
        ? T(`代码已是最新版本；桌面壳需要升级至 ${sh.version}`, `Code is up to date; desktop shell must be updated to ${sh.version}`)
        : T(`代码已是最新版本；桌面壳 ${sh.version} 可更新`, `Code is up to date; desktop shell ${sh.version} is available`);
      return shellInstallable
        ? T('代码和桌面壳均已是最新版本', 'Code and desktop shell are up to date')
        : T('代码已是最新版本；桌面壳请查看下载页', 'Code is up to date; check the download page for desktop shell updates');
    }
    case 'available': {
      const shell = s.kind === 'manual' || s.kind === 'shell';
      const v = s.version || (shell || !s.kind ? s.shellUpdate?.version : null) || '';
      if (s.kind === 'manual') return v
        ? T(`桌面壳 ${v} 可用，需要手动下载安装包`, `Desktop shell ${v} is available; download the installer manually`)
        : T('桌面壳有新版本，需要手动下载安装包', 'A desktop shell update is available; download the installer manually');
      if (s.kind === 'shell') return v ? T(`桌面壳 ${v} 可更新`, `Desktop shell ${v} is available`)
        : T('桌面壳有新版本可更新', 'A desktop shell update is available');
      if (s.kind && s.version) return T(`代码 ${s.version} 可更新`, `Code ${s.version} is available`);
      // No code version (e.g. state from an older shell that flagged a shell-only update as available).
      if (v) return T(`代码已是最新版本；桌面壳 ${v} 可更新`, `Code is up to date; desktop shell ${v} is available`);
      return T('有可用更新', 'An update is available');
    }
    case 'downloading': return T('正在下载…', 'Downloading…');
    case 'verifying': return T('正在校验文件…', 'Verifying…');
    case 'installing': return T('正在安装…', 'Installing…');
    case 'ready': return T(`${s.version} 已就绪，重启后生效`, `${s.version} is ready; restart to apply`);
    case 'error': return T('更新失败：', 'Update failed: ') + (s.error || '');
    case 'source': return T('源码运行，不支持自动更新（请用 git pull）', 'Running from source; use git pull to update');
    default: return T('尚未检查', 'Not checked yet');
  }
}

// Label of the primary install button on the status card, or null when there is nothing to install.
export function installLabel(s: UpdateStatus) {
  if (s.phase !== 'available') return null;
  if (s.kind === 'manual') return T('下载桌面安装包', 'Download desktop installer');
  if (s.kind === 'shell') return T('更新桌面壳', 'Update desktop shell');
  // A code install needs a concrete code version; shell-only updates use the shell row's button.
  return s.kind && s.version ? T('更新代码', 'Update code') : null;
}
