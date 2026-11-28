export interface ScrollPosition {
  scrollTop: number
  scrollHeight: number
  clientHeight: number
}

export class TranscriptFollow {
  following = true
  private previousTop = 0

  pause() { this.following = false }
  resume() { this.following = true; this.previousTop = 0 }

  update(position: ScrollPosition) {
    const { scrollTop, scrollHeight, clientHeight } = position
    if (scrollTop < this.previousTop - 1) this.pause()
    else if (scrollTop > this.previousTop + 1 && scrollHeight - clientHeight - scrollTop <= 48) this.resume()
    this.previousTop = scrollTop
  }
}

export const researchDepths = [
  { value: 'quick', label: '快速', description: '较少来源，优先快速回答' },
  { value: 'standard', label: '标准', description: '平衡查证范围与响应速度' },
  { value: 'deep', label: '深入', description: '查阅更多来源，按缺口补查' },
] as const
