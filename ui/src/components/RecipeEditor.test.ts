// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  creationOptions: vi.fn(),
  createRecipe: vi.fn(),
  myRecipe: vi.fn(),
}))
vi.mock('../lib/kitchen', async (importOriginal) => {
  const real = await importOriginal<typeof import('../lib/kitchen')>()
  return { ...real, kitchenApi: { ...real.kitchenApi, ...api } }
})

import { RecipeEditor } from './RecipeEditor'

const OPTIONS = { complexity_levels: [], categories: [], serving_units: [], ingredient_units: [], device_types: [], programs: [] }

describe('RecipeEditor', () => {
  let host: HTMLDivElement
  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    api.creationOptions.mockResolvedValue(OPTIONS)
    api.createRecipe.mockResolvedValue({ id: 5000 })
    api.myRecipe.mockReturnValue(new Promise(() => {}))
    host = document.createElement('div')
    document.body.append(host)
  })
  afterEach(() => { host.remove(); vi.clearAllMocks() })

  it('has no form to submit: Enter in a field never saves, only the Save button does', async () => {
    const root = createRoot(host)
    await act(async () => {
      root.render(createElement(RecipeEditor, { recipeId: null, onLogin: () => {}, onClose: () => {}, onChanged: () => {} }))
    })
    const name = host.querySelector<HTMLInputElement>('.editor input')!
    expect(name).not.toBeNull()
    // without a <form>, the browser has nothing to submit when Enter is pressed in an input
    expect(host.querySelector('form')).toBeNull()
    expect(name.form).toBeNull()
    await act(async () => {
      name.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    })
    expect(api.createRecipe).not.toHaveBeenCalled()

    const saveButton = [...host.querySelectorAll('button')].find((b) => b.textContent === 'Save draft')!
    expect(saveButton.type).toBe('button')
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
      setter.call(name, 'Zupa')
      name.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => { saveButton.click() })
    expect(api.createRecipe).toHaveBeenCalledTimes(1)
    await act(async () => root.unmount())
  })
})
