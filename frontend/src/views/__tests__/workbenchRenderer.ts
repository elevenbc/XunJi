import { createRenderer, nextTick } from 'vue'

// Minimal host for exercising Vue component events in Vitest's Node environment.
export class TestElement extends EventTarget {
  parent: TestElement | null = null
  children: TestElement[] = []
  props: Record<string, unknown> = {}
  style = { display: '' }
  value = ''
  constructor(readonly tag: string, public text = '') { super() }
  showModal() { this.props.open = true }
  querySelector() { return null }
  get options() { return this.children.filter(el => el.tag === 'option') }
  get content(): string { return this.text + this.children.map(c => c.content).join('') }
  find(tag: string, match: (el: TestElement) => boolean): TestElement {
    const result = this.descendants().find(el => el.tag === tag && match(el))
    if (!result) throw new Error('Missing ' + tag + ' in ' + this.content)
    return result
  }
  private descendants(): TestElement[] {
    return this.children.flatMap(c => [c, ...c.descendants()])
  }
  button(label: string) {
    return this.find('button', el => el.props.title === label || el.content.trim() === label)
  }
  async click() {
    if (this.props.disabled) throw new Error('Button is disabled')
    await (this.props.onClick as () => unknown)()
    await nextTick()
  }
}

function remove(el: TestElement) {
  if (el.parent) el.parent.children.splice(el.parent.children.indexOf(el), 1)
  el.parent = null
}

function insert(el: TestElement, parent: TestElement, anchor?: TestElement | null) {
  remove(el)
  el.parent = parent
  if (anchor) parent.children.splice(parent.children.indexOf(anchor), 0, el)
  else parent.children.push(el)
}

export const renderer = createRenderer<TestElement, TestElement>({
  createElement: tag => new TestElement(tag),
  createText: text => new TestElement('text', text),
  createComment: () => new TestElement('comment'),
  setText: (el, text) => { el.text = text },
  setElementText: (el, text) => { el.children = []; el.text = text },
  patchProp: (el, key, _, value) => { el.props[key] = value },
  parentNode: el => el.parent,
  nextSibling(el) {
    const siblings = el.parent?.children ?? []
    return siblings[siblings.indexOf(el) + 1] ?? null
  },
  insert,
  insertStaticContent(content, parent, anchor) {
    const node = new TestElement('static', content)
    insert(node, parent, anchor)
    return [node, node]
  },
  remove,
})
