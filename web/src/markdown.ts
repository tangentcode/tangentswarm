// The text of a transcript message as Markdown (tangentswarm #949).
//
// A transcript carries untrusted text (web pages, issues, tool output that an agent quotes), so
// the output is safe by construction: raw HTML is off, and markdown-it escapes it as text. A link
// opens in a new tab, and only an absolute http, https or mailto link is a link: a relative one
// (a file path) would point into this site. An image is a link too, so that no message makes the
// browser load a URL.
import MarkdownIt from 'markdown-it';

const SAFE_LINK = /^(?:https?:\/\/|mailto:)/i;

const md = new MarkdownIt({ html: false, breaks: true, linkify: true });
md.linkify.set({ fuzzyLink: false, fuzzyEmail: false });   // README.md and deploy.py are file names, not sites
md.disable('image');
md.validateLink = (url: string): boolean => SAFE_LINK.test(url.trim());

md.renderer.rules.link_open = (tokens, i, options, _env, self) => {
  tokens[i].attrSet('target', '_blank');
  tokens[i].attrSet('rel', 'noopener noreferrer');
  return self.renderToken(tokens, i, options);
};
// a wide table scrolls in its own box
md.renderer.rules.table_open = () => '<div class="mdtable"><table>\n';
md.renderer.rules.table_close = () => '</table></div>\n';

const escText = (s: string): string => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

// Safe HTML. A text that the renderer fails on shows as plain text, so that one message never
// hides the transcript.
export function markdownHtml(text: unknown): string {
  const s = String(text ?? '');
  try {
    return md.render(s);
  } catch {
    return `<div class="mdplain">${escText(s)}</div>`;
  }
}
