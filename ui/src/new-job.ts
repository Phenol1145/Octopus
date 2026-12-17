export interface JobDraft {
  node_id: string;
  command: string;
  name: string;
  project: string;
  gpu_indices: string;
  workdir: string;
  start_billing: boolean;
}

export function createJobDraft(): JobDraft {
  return {
    node_id: '', command: '', name: '', project: 'default',
    gpu_indices: '', workdir: '', start_billing: true,
  };
}

function directNodes(nodes: any[]) {
  return nodes.filter(node => node.role === 'direct' && node.provider !== 'slurm' && node.node_id);
}

function parseGpuIds(value: string): number[] | null {
  if (!value.trim()) return null;
  const ids = value.split(/[,，]/).map(part => {
    const id = Number(part);
    if (!/^\d+$/.test(part.trim()) || !Number.isSafeInteger(id)) {
      throw new Error('GPU 编号请用逗号分隔，例如 0,2。');
    }
    return id;
  });
  if (new Set(ids).size !== ids.length) throw new Error('GPU 编号不能重复。');
  return ids;
}

export function jobArgs(draft: JobDraft, nodes: any[]): Record<string, unknown> {
  if (!directNodes(nodes).some(node => node.node_id === draft.node_id)) {
    throw new Error('请选择可用的直连节点。');
  }
  if (!draft.command.trim()) throw new Error('请填写要在远端运行的命令。');
  return {
    node_id: draft.node_id,
    command: draft.command,
    name: draft.name.trim(),
    project: draft.project.trim() || 'default',
    workdir: draft.workdir.trim() || null,
    gpu_indices: parseGpuIds(draft.gpu_indices),
    start_billing: draft.start_billing,
  };
}

function esc(value: string) {
  return value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#39;');
}

export function renderNewJob(draft: JobDraft, nodes: any[], loading: boolean): string {
  const targets = directNodes(nodes);
  if (!targets.length) {
    return `<div class="empty">
      <p>后台任务需要直连节点。Slurm 登录节点请用集群队列提交。</p>
      <button class="primary" data-action="toggle-add-node">新建节点</button>
    </div>`;
  }

  const target = targets.find(node => node.node_id === draft.node_id);
  const options = targets.map(node => `
    <option value="${esc(node.node_id)}" ${node === target ? 'selected' : ''}>${esc(node.node_id)}${node.host ? ' · ' + esc(node.host) : ''}</option>
  `).join('');

  return `<div class="card job-form">
    <div>
      <div class="actions">
        <label for="job-node">运行节点</label>
        <button class="ghost btn-sm" data-action="toggle-add-node" ${loading ? 'disabled' : ''}>＋ 新建节点</button>
      </div>
      <select id="job-node" data-job-field="node_id" required>
        <option value="" disabled ${target ? '' : 'selected'}>选择直连节点</option>
        ${options}
      </select>
    </div>
    <div class="form-grid">
      <label>任务名称
        <input data-job-field="name" value="${esc(draft.name)}" placeholder="留空以命令开头命名">
      </label>
      <label>GPU 编号
        <input data-job-field="gpu_indices" value="${esc(draft.gpu_indices)}" placeholder="可选，如 0,2">
      </label>
    </div>
    <label>运行命令
      <textarea data-job-field="command" rows="4" spellcheck="false" required
        placeholder="python train.py --epochs 10">${esc(draft.command)}</textarea>
    </label>
    <details ${draft.workdir || draft.project !== 'default' ? 'open' : ''}>
      <summary>工作目录与项目</summary>
      <div class="form-grid">
        <label>远端工作目录
          <input data-job-field="workdir" value="${esc(draft.workdir)}" placeholder="${esc(target?.workdir || '沿用节点设置')}">
        </label>
        <label>所属项目
          <input data-job-field="project" value="${esc(draft.project)}" placeholder="default">
        </label>
      </div>
    </details>
    <label class="checkbox-label">
      <input type="checkbox" data-job-field="start_billing" ${draft.start_billing ? 'checked' : ''}>
      按节点费率开启本地记账
    </label>
    <div class="actions">
      <button class="primary" data-action="submit-job" ${loading ? 'disabled' : ''}>立即运行</button>
      <span class="job-hint">${target
        ? `将在 <strong>${esc(target.node_id)}</strong> 后台执行，断开连接后继续运行。`
        : '提交后将在所选节点后台执行。'}</span>
    </div>
  </div>`;
}
