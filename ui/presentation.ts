function nextFrame(signal: AbortSignal): Promise<void> {
  return new Promise(resolve => {
    let frame: number | undefined
    const finish = () => {
      clearTimeout(timer)
      if (frame !== undefined && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(frame)
      signal.removeEventListener('abort', finish)
      resolve()
    }
    const timer = setTimeout(finish, 50)
    signal.addEventListener('abort', finish, { once: true })
    if (typeof requestAnimationFrame === 'function') frame = requestAnimationFrame(finish)
    if (signal.aborted) finish()
  })
}

export async function presentAnswer(
  answer: string, signal: AbortSignal, show: (text: string) => void,
  frame: (signal: AbortSignal) => Promise<void> = nextFrame,
  animate = typeof requestAnimationFrame === 'function' && !(typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches),
): Promise<void> {
  const characters = Array.from(answer)
  const step = Math.max(12, Math.ceil(characters.length / 180))
  let previous = ''
  for (let end = step; end < characters.length; end += step) {
    if (!animate || signal.aborted || (typeof document !== 'undefined' && document.hidden)) break
    let text = characters.slice(0, end).join('')
    // 不显示半个引用编号，编号投影从首次出现起就与最终结果一致。
    text = text.replace(/\[(?:E[0-9]*)?$/u, '')
    if (text !== previous) { show(text); previous = text }
    await frame(signal)
  }
  show(answer)
}
