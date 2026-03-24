const uploadArea = document.getElementById('uploadArea');
const fileInput = document.getElementById('fileInput');
const fileInfo = document.getElementById('fileInfo');
const fileName = document.getElementById('fileName');
const accountCount = document.getElementById('accountCount');
const startBtn = document.getElementById('startBtn');
const stopBtn = document.getElementById('stopBtn');
const clearBtn = document.getElementById('clearBtn');
const toggleLogBtn = document.getElementById('toggleLogBtn');
const output = document.getElementById('output');
const logPanel = document.getElementById('logPanel');
const loadingSpinner = document.getElementById('loadingSpinner');
const useProxyCheckbox = document.getElementById('useProxy');
const proxySettings = document.getElementById('proxySettings');
const proxyType = document.getElementById('proxyType');
const fixedProxySection = document.getElementById('fixedProxySection');
const autoProxySection = document.getElementById('autoProxySection');
const resultsList = document.getElementById('resultsList');

const metricTotal = document.getElementById('metricTotal');
const metricDone = document.getElementById('metricDone');
const metricSuccess = document.getElementById('metricSuccess');
const metricFail = document.getElementById('metricFail');
const metricRate = document.getElementById('metricRate');
const metricRetry = document.getElementById('metricRetry');
const taskHint = document.getElementById('taskHint');
const resultBody = document.getElementById('resultBody');
const emptyRow = document.getElementById('emptyRow');

let uploadedFile = null;
let eventSource = null;
let lastRowEmail = null;

const taskState = {
    total: 0,
    done: 0,
    success: 0,
    fail: 0,
    retry: 0,
    rows: new Map(),
};

function resetBoard() {
    taskState.total = 0;
    taskState.done = 0;
    taskState.success = 0;
    taskState.fail = 0;
    taskState.retry = 0;
    taskState.rows.clear();
    lastRowEmail = null;

    metricTotal.textContent = '0';
    metricDone.textContent = '0';
    metricSuccess.textContent = '0';
    metricFail.textContent = '0';
    metricRate.textContent = '0%';
    metricRetry.textContent = '0';

    resultBody.innerHTML = '';
    resultBody.appendChild(emptyRow);
    emptyRow.style.display = '';
}

function updateMetrics() {
    metricTotal.textContent = String(taskState.total);
    metricDone.textContent = String(taskState.done);
    metricSuccess.textContent = String(taskState.success);
    metricFail.textContent = String(taskState.fail);
    metricRetry.textContent = String(taskState.retry);

    const rate = taskState.done > 0 ? Math.round((taskState.success / taskState.done) * 100) : 0;
    metricRate.textContent = `${rate}%`;
}

function upsertResultRow(row) {
    if (!taskState.rows.has(row.email)) {
        taskState.rows.set(row.email, row);
    } else {
        const prev = taskState.rows.get(row.email);
        if (prev.status === '失败' && row.status === '失败') {
            taskState.retry += 1;
        }
        taskState.rows.set(row.email, row);
    }

    taskState.done = taskState.rows.size;
    taskState.success = Array.from(taskState.rows.values()).filter((item) => item.status === '成功').length;
    taskState.fail = taskState.done - taskState.success;

    renderResultTable();
    updateMetrics();
}

function renderResultTable() {
    const rows = Array.from(taskState.rows.values());

    resultBody.innerHTML = '';
    if (rows.length === 0) {
        resultBody.appendChild(emptyRow);
        emptyRow.style.display = '';
        return;
    }

    emptyRow.style.display = 'none';

    rows.forEach((row) => {
        const tr = document.createElement('tr');
        const statusClass = row.status === '成功' ? 'ok' : 'fail';

        tr.innerHTML = `
            <td title="${escapeHtml(row.email)}">${escapeHtml(row.email)}</td>
            <td>${escapeHtml(row.proxy || '-')}</td>
            <td><span class="status-pill ${statusClass}">${row.status}</span></td>
            <td title="${escapeHtml(row.reason)}">${escapeHtml(row.reason)}</td>
        `;

        resultBody.appendChild(tr);
    });
}

function parseProgressLine(message) {
    if (!message) {
        return;
    }

    const totalMatch = message.match(/^共\s+(\d+)\s+个账号待测试/);
    if (totalMatch) {
        taskState.total = parseInt(totalMatch[1], 10) || 0;
        updateMetrics();
        return;
    }

    const summaryMatch = message.match(/^总计：成功\s+(\d+)\s+\/\s+失败\s+(\d+)\s+\/\s+共\s+(\d+)/);
    if (summaryMatch) {
        taskState.success = parseInt(summaryMatch[1], 10) || 0;
        taskState.fail = parseInt(summaryMatch[2], 10) || 0;
        taskState.total = parseInt(summaryMatch[3], 10) || taskState.total;
        taskState.done = taskState.success + taskState.fail;
        updateMetrics();
        return;
    }

    const line = message.trim();
    const rowMatchWithProxy = line.match(/^\s*(\S+@\S+)\s+(\S+)\s+(✓|✗)\s+(成功|失败|异常)\s*(.*)$/);
    const rowMatchNoProxy = line.match(/^\s*(\S+@\S+)\s+(✓|✗)\s+(成功|失败|异常)\s*(.*)$/);

    if (rowMatchWithProxy) {
        const [, email, proxy, mark, status, reasonRaw] = rowMatchWithProxy;
        const finalStatus = mark === '✓' ? '成功' : status;
        const reason = reasonRaw && reasonRaw.trim() ? reasonRaw.trim() : '-';
        upsertResultRow({
            email,
            proxy,
            status: finalStatus,
            reason,
        });
        lastRowEmail = email;
        return;
    }

    if (rowMatchNoProxy) {
        const [, email, mark, status, reasonRaw] = rowMatchNoProxy;
        const finalStatus = mark === '✓' ? '成功' : status;
        const reason = reasonRaw && reasonRaw.trim() ? reasonRaw.trim() : '-';
        upsertResultRow({
            email,
            proxy: '-',
            status: finalStatus,
            reason,
        });
        lastRowEmail = email;
        return;
    }

    const continuationMatch = line.match(/^\[(\w+_?\w*)\]\s+(.+)$/);
    if (continuationMatch && lastRowEmail && taskState.rows.has(lastRowEmail)) {
        const prev = taskState.rows.get(lastRowEmail);
        prev.reason = `[${continuationMatch[1]}] ${continuationMatch[2]}`;
        upsertResultRow(prev);
    }
}

function addOutput(message, level = 'output') {
    const line = document.createElement('div');
    line.className = `output-line ${level}`;
    line.textContent = message;
    output.appendChild(line);
    output.scrollTop = output.scrollHeight;
    parseProgressLine(message);
}

function showError(message) {
    addOutput(`✗ ${message}`, 'error');
}

function escapeHtml(str) {
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}

uploadArea.addEventListener('click', () => fileInput.click());

fileInput.addEventListener('change', handleFileSelect);

uploadArea.addEventListener('dragover', (e) => {
    e.preventDefault();
    uploadArea.classList.add('drag-over');
});

uploadArea.addEventListener('dragleave', () => {
    uploadArea.classList.remove('drag-over');
});

uploadArea.addEventListener('drop', (e) => {
    e.preventDefault();
    uploadArea.classList.remove('drag-over');
    const files = e.dataTransfer.files;
    if (files.length > 0) {
        fileInput.files = files;
        handleFileSelect();
    }
});

async function handleFileSelect() {
    const file = fileInput.files[0];
    if (!file) return;

    if (!file.name.endsWith('.txt')) {
        showError('只支持 .txt 文件');
        return;
    }

    const formData = new FormData();
    formData.append('file', file);

    try {
        const response = await fetch('/api/upload', {
            method: 'POST',
            body: formData,
        });

        const data = await response.json();
        if (data.success) {
            uploadedFile = data.filename;
            fileName.textContent = `文件: ${data.original_name}`;
            accountCount.textContent = data.account_count;
            fileInfo.style.display = 'block';
            uploadArea.style.display = 'none';
            startBtn.disabled = false;

            taskState.total = data.account_count || 0;
            updateMetrics();
            addOutput(`已上传 ${data.original_name}，共 ${data.account_count} 个账号`, 'success');
        } else {
            showError(data.error || '上传失败');
        }
    } catch (error) {
        showError(`上传失败: ${error.message}`);
    }
}

useProxyCheckbox.addEventListener('change', (e) => {
    proxySettings.style.display = e.target.checked ? 'block' : 'none';
});

proxyType.addEventListener('change', (e) => {
    const isFixed = e.target.value === 'fixed';
    fixedProxySection.style.display = isFixed ? 'block' : 'none';
    autoProxySection.style.display = isFixed ? 'none' : 'block';
});

startBtn.addEventListener('click', startTest);

async function startTest() {
    if (!uploadedFile) {
        showError('请先上传账号文件');
        return;
    }

    resetBoard();
    output.innerHTML = '';
    taskHint.textContent = '运行中';
    taskHint.classList.add('running');

    const params = {
        file: uploadedFile,
        client_id: document.getElementById('clientId').value,
        tenant: document.getElementById('tenant').value,
        use_proxy: useProxyCheckbox.checked,
        proxy_timeout: parseFloat(document.getElementById('proxyTimeout').value),
    };

    if (useProxyCheckbox.checked) {
        if (proxyType.value === 'fixed') {
            const fixedProxy = document.getElementById('fixedProxy').value;
            if (!fixedProxy) {
                showError('请输入固定代理地址');
                return;
            }
            params.fixed_proxy = fixedProxy;
        } else {
            params.proxy_count = parseInt(document.getElementById('proxyCount').value, 10);
        }
    }

    startBtn.style.display = 'none';
    stopBtn.style.display = 'inline-flex';
    loadingSpinner.style.display = 'flex';

    addOutput('正在启动测试...', 'info');

    try {
        const response = await fetch('/api/run-test', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(params),
        });

        if (!response.ok) {
            const error = await response.json();
            throw new Error(error.error || '启动测试失败');
        }

        listenToProgress();
    } catch (error) {
        addOutput(`启动失败: ${error.message}`, 'error');
        endTest();
    }
}

function listenToProgress() {
    if (eventSource) {
        eventSource.close();
    }

    eventSource = new EventSource('/api/progress');

    eventSource.onmessage = (event) => {
        const data = JSON.parse(event.data);

        if (data.type === 'complete') {
            eventSource.close();
            eventSource = null;
            addOutput('测试已完成', 'success');
            endTest();
            loadResults();
            return;
        }

        if (data.type === 'row' && data.row) {
            upsertResultRow(data.row);
        }

        if (data.type === 'metric' && data.metric) {
            if (typeof data.metric.total === 'number') {
                taskState.total = data.metric.total;
            }
            if (typeof data.metric.success === 'number') {
                taskState.success = data.metric.success;
            }
            if (typeof data.metric.fail === 'number') {
                taskState.fail = data.metric.fail;
            }
            if (typeof data.metric.success === 'number' || typeof data.metric.fail === 'number') {
                taskState.done = taskState.success + taskState.fail;
            }
            updateMetrics();
        }

        addOutput(data.message || '', data.level || 'output');
    };

    eventSource.onerror = () => {
        if (eventSource) {
            eventSource.close();
            eventSource = null;
        }
        addOutput('实时连接断开', 'warning');
        endTest();
    };
}

stopBtn.addEventListener('click', () => {
    if (eventSource) {
        eventSource.close();
        eventSource = null;
    }
    addOutput('已停止前端监听，后台任务可能仍在运行', 'warning');
    endTest();
});

function endTest() {
    startBtn.style.display = 'inline-flex';
    stopBtn.style.display = 'none';
    loadingSpinner.style.display = 'none';
    taskHint.textContent = '等待开始';
    taskHint.classList.remove('running');
    updateMetrics();
}

clearBtn.addEventListener('click', () => {
    output.innerHTML = '';
});

toggleLogBtn.addEventListener('click', () => {
    const collapsed = logPanel.classList.toggle('collapsed');
    toggleLogBtn.textContent = collapsed ? '展开' : '折叠';
});

async function loadResults() {
    try {
        const response = await fetch('/api/results');
        const results = await response.json();

        resultsList.innerHTML = '';
        if (results.length === 0) {
            resultsList.innerHTML = '<p style="color: #94a3b8; text-align: center; padding: 0.8rem;">暂无结果</p>';
            return;
        }

        results.sort((a, b) => new Date(b.time) - new Date(a.time));

        results.forEach((result) => {
            const item = document.createElement('a');
            item.href = `/api/download-result/${encodeURIComponent(result.filename)}`;
            item.download = result.filename;
            item.className = 'result-item';

            const time = new Date(result.time).toLocaleString('zh-CN');
            item.innerHTML = `
                <span class="result-item-name">${escapeHtml(result.filename)}</span>
                <span class="result-item-time">${escapeHtml(time)}</span>
            `;

            resultsList.appendChild(item);
        });
    } catch (error) {
        console.error('加载结果失败:', error);
    }
}

document.addEventListener('DOMContentLoaded', () => {
    resetBoard();
    loadResults();
});

setInterval(loadResults, 30000);
