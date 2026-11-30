import { readFileSync } from 'node:fs';

const catalog = JSON.parse(readFileSync(new URL('../tools/catalog.json', import.meta.url), 'utf8'));

export function hostTools(capability) {
  if (!Object.hasOwn(catalog, capability)) throw new RangeError('Unknown host-tool capability');
  return structuredClone(catalog[capability]);
}
