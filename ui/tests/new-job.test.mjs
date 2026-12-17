import test from 'node:test';
import assert from 'node:assert/strict';
import { createJobDraft, jobArgs, renderNewJob } from '../src/new-job.ts';

const direct = { node_id: 'alpha', role: 'direct', host: 'box.test', workdir: '/opt/train' };
const login = { node_id: 'cluster', role: 'slurm_login' };
const nodes = [login, direct];
const task = { ...createJobDraft(), node_id: 'alpha', command: 'python train.py' };

test('a new draft requires an explicit direct node and a nonempty command', () => {
  assert.throws(() => jobArgs({ ...createJobDraft(), command: 'pwd' }, nodes), /节点/);
  assert.throws(() => jobArgs({ ...task, command: '  \n' }, nodes), /命令/);
  assert.throws(() => jobArgs({ ...task, node_id: 'cluster' }, nodes), /节点/);
  assert.throws(() => jobArgs(task, [login]), /节点/);
});

test('blank overrides inherit the node configuration and default project', () => {
  assert.deepEqual(jobArgs({ ...task, project: ' ', workdir: '  ' }, nodes), {
    node_id: 'alpha', command: 'python train.py', name: '', project: 'default',
    gpu_indices: null, workdir: null, start_billing: true,
  });
});

test('submit preserves shell content, GPU order and opt-out from local billing', () => {
  const command = 'echo "$PWD"\npython train.py --label "a & b"';
  const draft = {
    ...task, command, name: ' run ', gpu_indices: '2， 0,1', start_billing: false,
    workdir: ' ~/my repo ', project: ' abc ',
  };
  assert.deepEqual(jobArgs(draft, nodes), {
    node_id: 'alpha', command, name: 'run', project: 'abc', workdir: '~/my repo',
    gpu_indices: [2, 0, 1], start_billing: false,
  });
});

test('GPU parsing rejects partial numbers, gaps, duplicate IDs and lossy conversion', () => {
  for (const gpu_indices of ['-1', '1.2', '0x2', '2,', '0,,1', '1a', '1,01', '9007199254740993']) {
    assert.throws(() => jobArgs({ ...task, gpu_indices }, nodes), /GPU/, gpu_indices);
  }
});

test('only direct nodes are offered and the add-node route is always available', () => {
  const empty = renderNewJob(task, [login], false);
  assert.match(empty, /data-action="toggle-add-node"/);
  assert.doesNotMatch(empty, /data-action="submit-job"/);
  const form = renderNewJob(task, nodes, true);
  assert.match(form, /data-action="toggle-add-node"/);
  assert.doesNotMatch(form, /value="cluster"/);
  assert.match(form, /value="alpha"[^>]*selected/);
  assert.match(form, /data-action="submit-job"[^>]*disabled/);
});

test('node and draft values cannot insert tags or attributes into the form', () => {
  const unsafe = '"></textarea><img src=x>';
  const node = { ...direct, node_id: unsafe, host: unsafe, workdir: unsafe };
  const form = renderNewJob({
    ...task, node_id: unsafe, command: unsafe, project: unsafe, name: unsafe, gpu_indices: unsafe,
  }, [node], false);
  assert.doesNotMatch(form, /<img/);
  assert.match(form, /&lt;img/);
});
