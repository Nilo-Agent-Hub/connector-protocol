import type { ProjectListing, RuntimeCapabilities, RuntimeRequest } from '../contracts/runtime-core.js';
import type * as Legacy from '../contracts/runtime.js';

const projects: Pick<RuntimeCapabilities, 'manageProjects' | 'createProjectFolder' | 'createDirectory'> = { manageProjects: true };
projects.createProjectFolder = true;
projects.createDirectory = true;
const create: Pick<RuntimeRequest, 'kind' | 'payload' | 'result'> = {
  kind: 'create-project-folder',
  payload: { directoryId: 'parent', folder: 'notes', name: 'Notes', soul: 'Initial text' },
  result: { project: { id: 'example', name: 'Notes', path: '/workspace/notes' } },
};
const compatible: Pick<Legacy.RuntimeRequest, 'kind' | 'payload' | 'result'> = create;
// @ts-expect-error Clients cannot supply initialization file paths.
create.payload.files = ['example.md'];

const createDir: Pick<RuntimeRequest, 'kind' | 'payload' | 'result'> = {
  kind: 'create-directory',
  payload: { directoryId: 'parent', folder: 'sub' },
  result: { directory: { id: 'child', name: 'sub', path: '/workspace/sub' } },
};
const compatibleDir: Pick<Legacy.RuntimeRequest, 'kind' | 'payload' | 'result'> = createDir;
const listing: ProjectListing = {
  current: null,
  parentId: null,
  directories: [{ id: 'bots', name: 'nilo-bots', path: '/home/user/nilo-bots' }],
  truncated: false,
  defaultBotRootId: 'bots',
};
void compatible;
void compatibleDir;
void listing;

const origin: Pick<RuntimeCapabilities, 'requestOrigin'> = {};
origin.requestOrigin = true;
const trustedReads: Pick<Legacy.RuntimeCapabilities, 'requestOrigin'> = origin;
// @ts-expect-error Origin support is a flag, never a caller-selected conversation.
trustedReads.requestOrigin = 'target';
