"""Flask Web UI for Outlook Login Testing"""

import os
import sys
import json
import time
import re
import traceback
import subprocess
from pathlib import Path
from functools import wraps
from datetime import datetime
from flask import Flask, render_template, request, jsonify, send_file
from werkzeug.utils import secure_filename
import threading

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max
app.config['UPLOAD_FOLDER'] = os.path.join(os.path.dirname(__file__), 'uploads')
app.config['RESULT_FOLDER'] = os.path.join(os.path.dirname(__file__), 'results')

# 创建必要的文件夹
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
os.makedirs(app.config['RESULT_FOLDER'], exist_ok=True)

# 全局测试状态
test_state = {
    'running': False,
    'progress': [],
    'current_test': None,
}


def format_output(message, level='info', **extra):
    """格式化输出消息"""
    payload = {
        'timestamp': datetime.now().isoformat(),
        'level': level,
        'message': message
    }
    payload.update(extra)
    return payload


@app.route('/')
def index():
    """主页"""
    return render_template('index.html')


@app.route('/api/upload', methods=['POST'])
def upload_file():
    """处理文件上传"""
    if 'file' not in request.files:
        return jsonify({'error': '没有文件被提交'}), 400
    
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': '没有选择文件'}), 400
    
    if not file.filename.endswith('.txt'):
        return jsonify({'error': '只支持 .txt 文件'}), 400
    
    filename = secure_filename(file.filename)
    timestamp = int(time.time())
    new_filename = f"{timestamp}_{filename}"
    filepath = os.path.join(app.config['UPLOAD_FOLDER'], new_filename)
    file.save(filepath)
    
    # 读取文件行数
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            lines = f.readlines()
            account_count = len([l for l in lines if l.strip()])
    except:
        account_count = 0
    
    return jsonify({
        'success': True,
        'filename': new_filename,
        'account_count': account_count,
        'original_name': filename
    })


@app.route('/api/run-test', methods=['POST'])
def run_test():
    """运行测试（SSE流式响应）"""
    if test_state['running']:
        return jsonify({'error': '已有测试在运行中'}), 400
    
    params = request.json
    file_path = os.path.join(app.config['UPLOAD_FOLDER'], params.get('file'))
    
    if not os.path.exists(file_path):
        return jsonify({'error': '文件不存在'}), 400
    
    test_state['running'] = True
    test_state['progress'] = []
    test_state['current_test'] = None
    
    # 在后台线程运行测试
    def run_in_background():
        try:
            run_login_test(file_path, params)
        except Exception as e:
            test_state['progress'].append(format_output(f"错误: {str(e)}", 'error'))
            test_state['progress'].append(format_output(traceback.format_exc(), 'error'))
        finally:
            test_state['running'] = False
    
    thread = threading.Thread(target=run_in_background, daemon=True)
    thread.start()
    
    return jsonify({'success': True, 'message': '测试已启动'})


@app.route('/api/progress')
def get_progress():
    """获取进度（SSE）"""
    def generate():
        last_index = 0
        while True:
            if len(test_state['progress']) > last_index:
                new_messages = test_state['progress'][last_index:]
                for msg in new_messages:
                    yield f"data: {json.dumps(msg)}\n\n"
                last_index = len(test_state['progress'])
            
            if not test_state['running'] and last_index >= len(test_state['progress']):
                yield f"data: {json.dumps({'type': 'complete', 'message': '测试完成'})}\n\n"
                break
            
            time.sleep(0.1)
    
    return app.response_class(generate(), mimetype='text/event-stream',
                             headers={'Cache-Control': 'no-cache'})


@app.route('/api/results')
def list_results():
    """列出所有结果文件"""
    result_files = []
    if os.path.exists(app.config['RESULT_FOLDER']):
        for f in os.listdir(app.config['RESULT_FOLDER']):
            if f.endswith('.txt'):
                filepath = os.path.join(app.config['RESULT_FOLDER'], f)
                stat = os.stat(filepath)
                result_files.append({
                    'filename': f,
                    'size': stat.st_size,
                    'time': datetime.fromtimestamp(stat.st_mtime).isoformat()
                })
    
    return jsonify(result_files)


@app.route('/api/download-result/<filename>')
def download_result(filename):
    """下载结果文件"""
    filepath = os.path.join(app.config['RESULT_FOLDER'], secure_filename(filename))
    if os.path.exists(filepath):
        return send_file(filepath, as_attachment=True, download_name=filename)
    return jsonify({'error': '文件不存在'}), 404


def run_login_test(file_path, params):
    """运行登录测试"""
    test_state['progress'].append(format_output(f"账号文件: {os.path.basename(file_path)}", 'info'))
    test_state['progress'].append(format_output(f"参数: {json.dumps(params, ensure_ascii=False)}", 'info'))
    test_state['progress'].append(format_output("", 'info'))
    
    # 构建命令行参数
    cmd = [sys.executable, 'test_login.py', '-a', file_path]
    
    # 添加参数
    if params.get('client_id'):
        cmd.extend(['--client-id', params['client_id']])
    
    if params.get('tenant'):
        cmd.extend(['--tenant', params['tenant']])
    
    if params.get('use_proxy'):
        cmd.append('--use-proxy')
    
    if params.get('fixed_proxy'):
        cmd.extend(['--fixed-proxy', params['fixed_proxy']])
    
    if params.get('proxy_count'):
        cmd.extend(['--proxy-count', str(params['proxy_count'])])
    
    if params.get('proxy_timeout'):
        cmd.extend(['--proxy-timeout', str(params['proxy_timeout'])])
    
    test_state['progress'].append(format_output("启动测试...", 'info'))
    
    try:
        # 运行测试进程
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            cwd=os.path.dirname(__file__)
        )
        
        # 实时读取输出
        for line in process.stdout:
            line = line.rstrip('\n')
            if line:
                test_state['progress'].append(format_output(line, 'output'))

                text = line.strip()
                row_match_with_proxy = re.match(r'^\s*(\S+@\S+)\s+(\S+)\s+(✓|✗)\s+(成功|失败|异常)\s*(.*)$', text)
                row_match_no_proxy = re.match(r'^\s*(\S+@\S+)\s+(✓|✗)\s+(成功|失败|异常)\s*(.*)$', text)
                if row_match_with_proxy:
                    email, proxy, mark, status, reason = row_match_with_proxy.groups()
                    test_state['progress'].append(
                        format_output(
                            '',
                            'row',
                            type='row',
                            row={
                                'email': email,
                                'proxy': proxy,
                                'status': '成功' if mark == '✓' else status,
                                'reason': (reason or '-').strip(),
                            },
                        )
                    )
                elif row_match_no_proxy:
                    email, mark, status, reason = row_match_no_proxy.groups()
                    test_state['progress'].append(
                        format_output(
                            '',
                            'row',
                            type='row',
                            row={
                                'email': email,
                                'proxy': '-',
                                'status': '成功' if mark == '✓' else status,
                                'reason': (reason or '-').strip(),
                            },
                        )
                    )

                total_match = re.match(r'^共\s+(\d+)\s+个账号待测试', text)
                if total_match:
                    test_state['progress'].append(
                        format_output('', 'metric', type='metric', metric={'total': int(total_match.group(1))})
                    )

                summary_match = re.match(r'^总计：成功\s+(\d+)\s+/\s+失败\s+(\d+)\s+/\s+共\s+(\d+)', text)
                if summary_match:
                    succ, fail, total = summary_match.groups()
                    test_state['progress'].append(
                        format_output(
                            '',
                            'metric',
                            type='metric',
                            metric={'success': int(succ), 'fail': int(fail), 'total': int(total)},
                        )
                    )
        
        # 等待进程完成
        returncode = process.wait()
        
        if returncode == 0:
            test_state['progress'].append(format_output("✓ 测试成功完成", 'success'))
        else:
            stderr = process.stderr.read()
            if stderr:
                test_state['progress'].append(format_output(f"✗ 测试失败: {stderr}", 'error'))
            else:
                test_state['progress'].append(format_output(f"✗ 测试失败 (返回码: {returncode})", 'error'))
    
    except Exception as e:
        test_state['progress'].append(format_output(f"✗ 执行错误: {str(e)}", 'error'))


if __name__ == '__main__':
    app.run(debug=True, port=5000, host='127.0.0.1')
