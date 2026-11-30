import createDOMPurify from 'dompurify'
import { marked } from 'marked'

// Dedicated instance so the global DOMPurify is never mutated.
const purify = createDOMPurify(window)

const ALLOWED_TAGS = [
  'p', 'br', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'strong', 'b', 'em', 'i', 'del', 'code', 'pre',
  'blockquote', 'ul', 'ol', 'li', 'a', 'img', 'table', 'thead', 'tbody', 'tr', 'th', 'td',
]
const ALLOWED_ATTR = ['href', 'src', 'alt', 'title', 'target', 'rel', 'align']

// A same-origin path: starts with one "/", not "//", and no backslash (browsers read "/\" as "//").
const sameOrigin = (url: string) => {
  if (!/^\/(?![/\\])/.test(url) || url.includes('\\')) return false
  try {
    return new URL(url, window.location.origin).origin === window.location.origin
  } catch {
    return false
  }
}

// Agent text is untrusted: images must come from our own origin (the kitchen image proxy),
// every other link opens in a new tab without leaking the opener. `loading` is not in ALLOWED_ATTR,
// so no tag keeps one from the input; only images get it, set here, always lazy.
purify.addHook('afterSanitizeAttributes', (node) => {
  if (node.tagName === 'IMG' && !sameOrigin(node.getAttribute('src') ?? '')) {
    node.remove()
  } else if (node.tagName === 'IMG') {
    node.setAttribute('loading', 'lazy')
  } else if (node.tagName === 'A' && node.hasAttribute('href') && !sameOrigin(node.getAttribute('href') ?? '')) {
    node.setAttribute('target', '_blank')
    node.setAttribute('rel', 'noopener noreferrer')
  }
})

export function renderMarkdown(text: string): string {
  const html = marked.parse(text, { gfm: true, async: false })
  return purify.sanitize(html, { ALLOWED_TAGS, ALLOWED_ATTR })
}
