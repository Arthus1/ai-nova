// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import { renderMarkdown } from './markdown'

describe('renderMarkdown', () => {
  it('renders bold and lists', () => {
    const html = renderMarkdown('**b**\n\n- one\n- two')
    expect(html).toContain('<strong>b</strong>')
    expect(html).toContain('<li>one</li>')
  })
  it('keeps same-origin images', () => {
    expect(renderMarkdown('![x](/api/kitchen/v1/img?u=a)')).toContain('<img src="/api/kitchen/v1/img?u=a"')
  })
  it('drops external and protocol-relative images', () => {
    expect(renderMarkdown('![x](https://evil.test/a.png)')).not.toContain('<img')
    expect(renderMarkdown('![x](//evil.test/a.png)')).not.toContain('<img')
  })
  it('strips scripts and event handlers', () => {
    const html = renderMarkdown('<script>alert(1)</script>\n\n<img src="/a.png" onerror="x()">')
    expect(html).not.toContain('<script')
    expect(html).not.toContain('onerror')
  })
  it('opens external links safely', () => {
    const html = renderMarkdown('[a](https://x.test)')
    expect(html).toContain('rel="noopener noreferrer"')
    expect(html).toContain('target="_blank"')
  })
  it('keeps recipe links without target', () => {
    const html = renderMarkdown('[r](/#kitchen/recipe/1)')
    expect(html).toContain('href="/#kitchen/recipe/1"')
    expect(html).not.toContain('target')
  })

  describe('raw HTML allowlist', () => {
    const probes: Record<string, string> = {
      srcset: '<img src="/a.png" srcset="https://evil.test/a.png 2x">',
      picture: '<picture><source srcset="https://evil.test/a.png"><img src="/a.png"></picture>',
      video: '<video poster="https://evil.test/p.png" src="https://evil.test/v.mp4"></video>',
      audio: '<audio src="https://evil.test/a.mp3"></audio>',
      style: '<p style="background:url(https://evil.test/a.png)">x</p>',
      svg: '<svg><image href="https://evil.test/a.png"/></svg>',
      math: '<math><mi>x</mi></math>',
      form: '<form action="https://evil.test"><input name="q"></form>',
    }
    for (const [name, html] of Object.entries(probes)) {
      it(`strips ${name}`, () => {
        const out = renderMarkdown(html)
        expect(out).not.toMatch(/evil\.test|srcset|<source|<video|<audio|style=|<svg|<image|<math|<form|<input/)
      })
    }
  })
  it('drops a raw img with a backslash host', () => {
    expect(renderMarkdown('<img src="/\\evil.test/a.png">')).not.toContain('<img')
  })
  it('removes javascript: and data: hrefs', () => {
    expect(renderMarkdown('[a](javascript:alert(1))')).not.toContain('javascript:')
    expect(renderMarkdown('<a href="data:text/html,x">a</a>')).not.toContain('data:')
  })
  it('treats a backslash-host link as external', () => {
    const html = renderMarkdown('<a href="/\\x.test">a</a>')
    expect(html).toContain('rel="noopener noreferrer"')
  })
  it('lazy-loads images and allows loading only on img', () => {
    expect(renderMarkdown('![x](/api/kitchen/v1/img?u=a)')).toMatch(/<img [^>]*loading="lazy"/)
    expect(renderMarkdown('<img src="/a.png" loading="eager">')).toMatch(/<img [^>]*loading="lazy"/)
    expect(renderMarkdown('<a href="/x" loading="lazy">x</a>')).not.toContain('loading=')
    expect(renderMarkdown('<p loading="lazy">x</p>')).not.toContain('loading=')
  })
})
