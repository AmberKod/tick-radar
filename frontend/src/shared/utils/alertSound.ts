/**
 * Web Audio 轻量双音告警提示音（借鉴 all-stock-panel AlertToast，零外部音频资源依赖）。
 * 浏览器未授权自动播放或环境不支持 AudioContext 时静默降级，不抛异常。
 */
const STORAGE_KEY = 'tickradar:alert_sound_enabled'

export function isAlertSoundEnabled(): boolean {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    return raw === null ? true : raw === '1'
  } catch {
    return true
  }
}

export function setAlertSoundEnabled(enabled: boolean): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, enabled ? '1' : '0')
  } catch {
    // 隐私模式或存储受限时忽略持久化错误
  }
}

export function playAlertChime(): boolean {
  if (!isAlertSoundEnabled()) return false
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (!AudioCtx) return false
    const ctx = new AudioCtx()
    const now = ctx.currentTime
    const notes = [880, 1174.66] // A5 -> D6 清脆提示双音
    notes.forEach((freq, idx) => {
      const osc = ctx.createOscillator()
      const gain = ctx.createGain()
      osc.type = 'sine'
      osc.frequency.setValueAtTime(freq, now + idx * 0.12)
      gain.gain.setValueAtTime(0.0001, now + idx * 0.12)
      gain.gain.exponentialRampToValueAtTime(0.12, now + idx * 0.12 + 0.02)
      gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.12 + 0.14)
      osc.connect(gain)
      gain.connect(ctx.destination)
      osc.start(now + idx * 0.12)
      osc.stop(now + idx * 0.12 + 0.16)
    })
    window.setTimeout(() => { void ctx.close().catch(() => {}) }, 450)
    return true
  } catch {
    return false
  }
}
