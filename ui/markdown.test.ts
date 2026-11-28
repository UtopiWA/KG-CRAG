import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { Citation } from './api.ts'
import { renderAnswer } from './markdown.ts'

const paper: Citation = {
  citation_id: 'E3', evidence_id: 'source-1', title: 'A "paper" <test>', source_channels: ['dense'],
  paper_id: 'paper-a', section: 'Method', page: 3, url: null, external: false,
}

test('渲染论文结构、表格与编号投影，原文链接保留定位', () => {
  const html = renderAnswer('## 核心\n\n**解释** [E3]\n\n- 第一项\n- 第二项\n\n| 方法 | 分数 |\n| --- | --- |\n| A | 2 |', [paper])
  for (const tag of ['<h2>', '<strong>', '<ul>', '<table>']) assert.ok(html.includes(tag))
  assert.match(html, /href="#pdf\?paper_id=paper-a&amp;page=3&amp;citation=1"/u)
  assert.match(html, />\[E1\]<\/a>/u)
  assert.ok(html.includes('&quot;paper&quot; &lt;test&gt;'))
})

test('支持两类公式，代码与数学中的编号不误转引用', () => {
  const html = renderAnswer('行内 $x^2$ 和 \\(y_1\\)\n\n$$\np(x)=\\frac{1}{2}\n$$\n\n`[E3]`\n\n```text\n[E3]\n```\n\n$[E3]$\n\n[E3]', [paper])
  assert.match(html, /class="katex"/u)
  assert.match(html, /katex-display/u)
  assert.match(html, /<code>\[E3\]<\/code>/u)
  assert.equal((html.match(/class="inline-citation"/gu) ?? []).length, 1)
})

test('屏蔽 HTML、图片、危险链接、公式可信扩展，普通 HTTPS 可用', () => {
  const html = renderAnswer('<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>\n\n![图](https://image.test/x)\n\n[危险](javascript:alert(1)) [文件](file:///x) [网页](https://example.com/)\n\n$\\href{javascript:alert(1)}{x}$', [])
  assert.doesNotMatch(html, /<script|<img|onerror="|href="(?:javascript|file):/u)
  assert.match(html, /&lt;script&gt;/u)
  assert.match(html, /href="https:\/\/example.com\/" target="_blank" rel="noopener noreferrer"/u)
})

test('未知引用不绑定；没有链接的已知引用仍可打开证据', () => {
  const html = renderAnswer('[E1] [E3]', [{ ...paper, paper_id: null }])
  assert.ok(html.includes('[E1]'))
  assert.match(html, /data-evidence-id="E3"/u)
  assert.doesNotMatch(html, /<a /u)
})

test('未闭合与无效公式安全退化，恶意宏不无限展开', () => {
  for (const text of ['$\\invalidcommand{x}$', '$x^', '$$\nx^2', '$\\def\\x{\\x}\\x$']) {
    assert.doesNotThrow(() => renderAnswer(text, [paper]))
    assert.ok(renderAnswer(text, [paper]).length < 50000)
  }
  assert.match(renderAnswer('$\\frac{$', []), /katex-error/u)
})

test('长边缘化公式的求和、连乘、对齐和引用可同时渲染', () => {
  const formula = String.raw`$$
\begin{aligned}
p_{\mathrm{RAG\text{-}Sequence}}(y\mid x)
&\approx \sum_{z\in\operatorname{top\text{-}k}(p(\cdot\mid x))}
p_\eta(z\mid x)\prod_{i=1}^{N}p_\theta(y_i\mid x,z,y_{1:i-1}) \\
p_{\mathrm{RAG\text{-}Token}}(y\mid x)
&\approx \prod_{i=1}^{N}\sum_{z\in\operatorname{top\text{-}k}(p(\cdot\mid x))}
p_\eta(z\mid x)p_\theta(y_i\mid x,z,y_{1:i-1})
\end{aligned}
$$`
  const html = renderAnswer(formula + '\n\n[E3]', [paper])
  assert.doesNotMatch(html, /katex-error/u)
  assert.match(html, /katex-display/u)
  assert.match(html, /mtable/u)
  assert.equal((html.match(/class="inline-citation"/gu) ?? []).length, 1)
})
