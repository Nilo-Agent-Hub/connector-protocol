import type { RuntimeCapabilities, RuntimeRequest } from '../contracts/runtime-core.js';
import type * as Legacy from '../contracts/runtime.js';

const projects: Pick<RuntimeCapabilities, 'manageProjects' | 'createProjectFolder'> = { manageProjects: true };
projects.createProjectFolder = true;
const create: Pick<RuntimeRequest, 'kind' | 'payload' | 'result'> = {
  kind: 'create-project-folder',
  payload: { directoryId: 'parent', folder: 'notes', name: 'Notes', soul: 'Initial text' },
  result: { project: { id: 'example', name: 'Notes', path: '/workspace/notes' } },
};
const compatible: Pick<Legacy.RuntimeRequest, 'kind' | 'payload' | 'result'> = create;
// @ts-expect-error Clients cannot supply initialization file paths.
create.payload.files = ['example.md'];
