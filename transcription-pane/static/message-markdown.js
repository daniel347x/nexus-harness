/* Display only. Stored prose, Refine context and inspector snapshots stay exact. */
(() => {
  'use strict';
  const escape = value => value.replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let parser;
  const tags = ['p','br','h1','h2','h3','h4','h5','h6','strong','em','del','ul','ol','li',
    'blockquote','pre','code','hr','table','thead','tbody','tr','th','td','a'];
  // @beacon[
  //   id=opc-pane@renderMessageMarkdown,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Final user and assistant prose only: local GFM, escaped HTML, allow-list sanitization and safe links; unchanged bodies and streaming text bypass parsing.,
  // ]
  function render(node, source, markdown) {
    const available = globalThis.marked?.Marked && globalThis.DOMPurify?.isSupported;
    const mode = markdown && available ? 'markdown' : 'text';
    if (node._messageSource === source && node.dataset.rendering === mode) return;
    if (mode === 'markdown') {
      try {
        parser ||= new marked.Marked({gfm:true, breaks:false, async:false, renderer:{
          // Never let source HTML become markup, even before sanitization.
          html: token => escape(token.text),
          // No remote image loading/tracking from a conversation.
          image: token => escape(token.text || '')
        }});
        const fragment = DOMPurify.sanitize(parser.parse(source), {
          ALLOWED_TAGS:tags, ALLOWED_ATTR:['href','title','start','align','class'],
          ALLOW_DATA_ATTR:false, ALLOW_ARIA_ATTR:false, RETURN_DOM_FRAGMENT:true
        });
        for (const link of fragment.querySelectorAll('a')) {
          const href = link.getAttribute('href');
          let safe = false;
          try {
            const url = new URL(href, node.ownerDocument.baseURI);
            safe = href !== null && ['http:','https:','mailto:'].includes(url.protocol);
          } catch (_) { /* malformed destinations become ordinary text */ }
          if (safe) { link.setAttribute('target','_blank'); link.setAttribute('rel','noopener noreferrer'); }
          else link.removeAttribute('href');
        }
        node.replaceChildren(fragment);
      } catch (_) {
        // A library/load failure cannot lose a message or insert unsanitized HTML.
        node.textContent = source;
        node.dataset.rendering = 'text';
        node.title = 'Markdown unavailable; complete source text shown.';
        node._messageSource = source;
        return;
      }
    } else node.textContent = source;
    node.dataset.rendering = mode;
    node.title = markdown && !available ? 'Markdown unavailable; complete source text shown.' : '';
    node._messageSource = source;
  }
  globalThis.opcMessageMarkdown = Object.freeze({render});
})();
