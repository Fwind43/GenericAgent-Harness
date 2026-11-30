'use strict';

async function poll() {
  try {
    const state = await window.__TAURI__.core.invoke('startup_status');
    document.getElementById('status').textContent = state.error ? '启动失败' : state.stage;
    document.getElementById('detail').textContent = state.detail;
    if (state.error) {
      const error = document.getElementById('error');
      error.hidden = false;
      error.textContent = `${state.error}\n\n后端日志\n${state.log_file}`;
      return;
    }
  } catch (error) {
    document.getElementById('status').textContent = '无法读取启动状态';
    document.getElementById('detail').textContent = String(error);
    return;
  }
  window.setTimeout(poll, 250);
}

poll();
