import { describe, expect, it, vi, beforeEach } from 'vitest'
import { isAlertSoundEnabled, playAlertChime, setAlertSoundEnabled } from '../src/shared/utils/alertSound'

describe('前端告警提示音工具', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it('默认开启提示音，并支持静音持久化与静默跳过播放', () => {
    expect(isAlertSoundEnabled()).toBe(true)
    setAlertSoundEnabled(false)
    expect(isAlertSoundEnabled()).toBe(false)
    expect(playAlertChime()).toBe(false)

    setAlertSoundEnabled(true)
    expect(isAlertSoundEnabled()).toBe(true)
  })

  it('在存在 AudioContext 时合成双音并返回 true', () => {
    const start = vi.fn()
    const stop = vi.fn()
    const close = vi.fn().mockResolvedValue(undefined)
    class FakeAudioContext {
      currentTime = 0
      destination = {}
      createOscillator() {
        return {
          type: 'sine',
          frequency: { setValueAtTime: vi.fn() },
          connect: vi.fn(),
          start,
          stop,
        }
      }
      createGain() {
        return {
          gain: { setValueAtTime: vi.fn(), exponentialRampToValueAtTime: vi.fn() },
          connect: vi.fn(),
        }
      }
      close = close
    }
    vi.stubGlobal('AudioContext', FakeAudioContext)
    expect(playAlertChime()).toBe(true)
    expect(start).toHaveBeenCalledTimes(2)
    expect(stop).toHaveBeenCalledTimes(2)
    vi.unstubAllGlobals()
  })
})
