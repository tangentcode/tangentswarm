// tangentswarm #949: the messages of the Transcript view render as Markdown, and stay safe.
import {beforeAll, describe, expect, it, vi} from 'vitest'
import MarkdownIt from 'markdown-it'
import {markdownHtml} from './markdown.ts'

const dom = (text: unknown) => { const d = document.createElement('div'); d.innerHTML = markdownHtml(text); return d }
const F = '```'

const MESSAGE = `## Plan

- first
- second with \`code\`

${F}sh
echo "<b>hi</b>"
${F}

See [the issue](https://github.com/o/r/issues/1).`

describe('the Markdown of a message', () => {
  it('has a heading, a list, a code block and a link in a new tab', () => {
    const d = dom(MESSAGE)
    expect(d.querySelector('h2')!.textContent).toBe('Plan')
    expect([...d.querySelectorAll('ul > li')].map((e) => e.textContent)).toEqual(['first', 'second with code'])
    expect(d.querySelector('li code')!.textContent).toBe('code')
    expect(d.querySelector('pre > code')!.textContent).toBe('echo "<b>hi</b>"\n')
    const a = d.querySelector('a')!
    expect(a.textContent).toBe('the issue')
    expect(a.getAttribute('href')).toBe('https://github.com/o/r/issues/1')
    expect(a.getAttribute('target')).toBe('_blank')
    expect(a.getAttribute('rel')).toBe('noopener noreferrer')
  })

  it('has bold, italic, ordered lists and tables, and keeps single line breaks', () => {
    const d = dom('**b** and *i*\nnext\n\n1. one\n2. two\n\n| a | b |\n|---|---|\n| 1 | 2 |')
    expect(d.querySelector('strong')!.textContent).toBe('b')
    expect(d.querySelector('em')!.textContent).toBe('i')
    expect(d.querySelectorAll('p br').length).toBe(1)
    expect(d.querySelectorAll('ol > li').length).toBe(2)
    expect([...d.querySelectorAll('.mdtable > table th, .mdtable > table td')].map((e) => e.textContent)).toEqual(['a', 'b', '1', '2'])
  })

  it('links a bare URL in a new tab, but not a file name', () => {
    const d = dom('see https://example.com/x and README.md and deploy.py')
    expect([...d.querySelectorAll('a')].map((a) => [a.getAttribute('href'), a.getAttribute('target')])).toEqual([['https://example.com/x', '_blank']])
  })

  it('renders a code block with no end (a text that the server cut)', () => {
    expect(dom(`${F}\nab`).querySelector('pre > code')!.textContent).toContain('ab')
    expect(markdownHtml('')).toBe('')
    expect(markdownHtml(undefined)).toBe('')
  })
})

describe('untrusted text', () => {
  it('escapes raw HTML', () => {
    const text = '<script>alert(1)</script>\n\nand <img src=x onerror=alert(1)> inline'
    const html = markdownHtml(text)
    expect(html).toContain('&lt;script&gt;alert(1)&lt;/script&gt;')
    const d = dom(text)
    expect(d.querySelector('script, img')).toBeNull()
    expect(d.textContent).toContain('<img src=x onerror=alert(1)>')
  })

  it('makes no link of a script, data, file or relative URL', () => {
    for (const u of ['javascript:alert(1)', 'JaVaScRiPt:alert(1)', '&#106;avascript:alert(1)', 'data:text/html,x', 'data:image/png;base64,x',
      'vbscript:x', 'file:///etc/passwd', '//evil.example', '/site-logout', 'src/main.ts']) {
      expect(dom(`[x](${u})`).querySelector('a'), u).toBeNull()
      expect(dom(`<${u}>`).querySelector('a'), u).toBeNull()
    }
  })

  it('cannot leave an attribute', () => {
    const d = dom(`[x](https://e.example/"onclick="a 'y" onclick="b')\n\n${F}js" onclick="c\nz\n${F}`)
    expect(d.querySelector('pre > code')).not.toBeNull()
    expect(d.querySelector('[onclick]')).toBeNull()
  })

  it('loads no image: it is a link', () => {
    const d = dom('![shot](https://e.example/a.png)')
    expect(d.querySelector('img')).toBeNull()
    expect(d.querySelector('a')!.getAttribute('href')).toBe('https://e.example/a.png')
  })

  it('shows the escaped text when the renderer fails', () => {
    const spy = vi.spyOn(MarkdownIt.prototype, 'render').mockImplementation(() => { throw new Error('bad') })
    try { expect(markdownHtml('<b>x</b>')).toBe('<div class="mdplain">&lt;b&gt;x&lt;/b&gt;</div>') } finally { spy.mockRestore() }
  })
})

describe('the Transcript view in the page', () => {
  const SID = '0123abcd-0123-4567-89ab-0123456789ab'
  const q = (s: string) => document.querySelector(s) as HTMLElement
  const flush = () => new Promise((r) => setTimeout(r, 5))

  beforeAll(async () => {
    const data = {ok: true, session: 'agents', windows: [], parked: [{key: 'k1', name: 'w1', worktree: '/v/x', session: SID,
      has_screen: true, parked_at: 1, transcript_session: SID, ticket_info: {repo: 'o/r', number: 1, title: 'one'}}]}
    const entries = [
      {kind: 'user', ts: '', text: '**do** it <script>alert(1)</script>'},
      {kind: 'assistant', ts: '', text: MESSAGE},
      {kind: 'tool_use', ts: '', name: 'Bash', text: '{"command": "# not a heading"}'},
      {kind: 'tool_result', ts: '', text: '# out\n- **raw**'},
      {kind: 'meta', ts: '', text: '# note'}]
    let socket: any
    vi.stubGlobal('fetch', async (u: string) => new Response(JSON.stringify(
      String(u).includes('/windows') ? data
        : String(u).includes('/transcript') ? {ok: true, session: SID, start: 0, total: 5, size: 10, modified_at: 1, entries}
        : String(u).includes('/parked-screen') ? {ok: true, html: '# the **screen**'} : {ok: false, error: 'fake'}), {status: 200}))
    vi.stubGlobal('WebSocket', class { constructor() { socket = this } send() {} close() {} })
    document.body.innerHTML = '<div id="app"></div>'
    await import('./main.ts')
    socket.onopen()
    socket.onmessage({data: JSON.stringify({type: 'windows', data})})
    await flush()
    q('#parked-rows tr').click()
    await flush()
  })

  it('renders user and assistant messages', () => {
    expect(q('#transcript .tmsg.user .ttext strong').textContent).toBe('do')
    expect(q('#transcript script')).toBeNull()
    expect(q('#transcript .tmsg.user').textContent).toContain('<script>alert(1)</script>')
    expect(q('#transcript .tmsg.assistant .ttext h2').textContent).toBe('Plan')
  })

  it('keeps tool calls, tool output and notes preformatted, and the screen as it was', async () => {
    expect([...document.querySelectorAll('#transcript .tpre')].map((e) => e.innerHTML)).toEqual(
      ['{"command": "# not a heading"}', '# out\n- **raw**', '# note'])
    q('#pane-tabs [data-tab="screen"]').click()
    await flush()
    expect(q('#pane-screen').innerHTML).toBe('# the **screen**')
  })
})
