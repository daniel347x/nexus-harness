'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

test('conversation-notes binds the real composer engines and both styles to their matching names', () => {
  const source = fs.readFileSync(path.join(__dirname, 'conversation-notes.html'), 'utf8');
  const match = source.match(/const \[html,([^\]]+)\]=await Promise\.all\(\[([^\]]+)\]\.map\(read\)\)/);
  assert.ok(match, 'the existing source loader is present');
  const names = ['html', ...match[1].split(',').map(s => s.trim())];
  const files = [...match[2].matchAll(/'([^']+)'/g)].map(m => m[1]);
  assert.equal(names.length, files.length);
  const bindings = Object.fromEntries(names.map((name, i) => [name, files[i]]));
  for (const [name, file] of Object.entries({
    conversationModel: 'conversation.js', opcLoaderStructurePass: 'structure-pass.js',
    opcLoaderDictation: 'dictation.js', opcLoaderComposerCore: 'composer-core.js',
    opcLoaderComposer: 'composer.js', opcLoaderComposerView: 'composer-view.js',
    opcLoaderPhoneComposer: 'phone-composer.js', opcLoaderComposerDelivery: 'composer-delivery.js',
    opcLoaderDraftsCss: 'drafts.css', opcLoaderFlowCss: 'dictation-flow.css',
  })) assert.equal(bindings[name], file, name);
  for (const script of source.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)) new Function(script[1]);
});

test('the desktop parent loads the actual composer stack before the shared Note and Reply modules', () => {
  const source = fs.readFileSync(path.join(__dirname, 'conversation-notes.html'), 'utf8');
  const match = source.match(/for\(const src of \[([^\]]+)\]\)/);
  assert.ok(match);
  const stack = ['opcLoaderStructurePass', 'opcLoaderDictation', 'opcLoaderComposerCore',
    'opcLoaderComposer', 'opcLoaderComposerView', 'noteEditor', 'replyJs'];
  const names = match[1].split(',').map(s => s.trim());
  assert.deepEqual(names.slice(-stack.length), stack);
});
