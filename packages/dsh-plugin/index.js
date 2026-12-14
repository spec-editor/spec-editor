import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as skillFilesystem from '@deepseek-ai/dsh-skill-filesystem';

export const name = 'spec-editor';
export const inject = ['skills'];

const SKILLS_DIR = join(dirname(fileURLToPath(import.meta.url)), 'skills');

export function apply(ctx) {
  ctx.plugin(skillFilesystem, {
    providerName: 'spec-editor',
    includeDefaultRoots: false,
    customSkillDirs: [SKILLS_DIR],
    watch: false,
  });
}
