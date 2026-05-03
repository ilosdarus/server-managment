import os
import psutil
import time
import threading
import base64
import io
from datetime import datetime
from flask import Flask, render_template, jsonify, request
from flask_socketio import SocketIO, emit, join_room, leave_room
from PIL import ImageGrab
import ctypes
from ctypes import wintypes

app = Flask(__name__)
app.config['SECRET_KEY'] = 'server-management-secret-key-2024'
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='eventlet')

user_sessions = {}
chat_messages = []
active_users = {}

class WindowsSessionManager:
    def __init__(self):
        self.wtsapi32 = ctypes.windll.wtsapi32
        self.user32 = ctypes.windll.user32
        
        self.WTS_CURRENT_SERVER_HANDLE = wintypes.HANDLE(0)
        self.WTSUserName = 5
        self.WTSDomainName = 7
        self.WTSConnectState = 8
        
        self.WTS_CONNECTSTATE_CLASS = ctypes.c_int
        self.WTSActive = 0
        self.WTSConnected = 1
        self.WTSConnectQuery = 2
        self.WTSShadow = 3
        self.WTSDisconnected = 4
        self.WTSIdle = 5
        self.WTSListen = 6
        self.WTSReset = 7
        self.WTSDown = 8
        self.WTSInit = 9
        
        self.WTS_SESSION_INFO_1W = type('WTS_SESSION_INFO_1W', (ctypes.Structure,), {
            '_fields_': [
                ('ExecEnvId', wintypes.DWORD),
                ('State', self.WTS_CONNECTSTATE_CLASS),
                ('SessionId', wintypes.DWORD),
                ('pSessionName', ctypes.c_wchar_p),
                ('pHostName', ctypes.c_wchar_p),
                ('pUserName', ctypes.c_wchar_p),
                ('pDomainName', ctypes.c_wchar_p),
                ('pFarmName', ctypes.c_wchar_p),
            ]
        })

    def get_active_sessions(self):
        sessions = []
        pSessionInfo = ctypes.POINTER(self.WTS_SESSION_INFO_1W)()
        pCount = wintypes.DWORD(0)
        
        try:
            result = self.wtsapi32.WTSEnumerateSessionsExW(
                self.WTS_CURRENT_SERVER_HANDLE,
                ctypes.byref(wintypes.DWORD(1)),
                0,
                ctypes.byref(pSessionInfo),
                ctypes.byref(pCount)
            )
            
            if result:
                for i in range(pCount.value):
                    session = pSessionInfo[i]
                    state = self._get_state_string(session.State)
                    if session.pUserName and state in ['Active', 'Connected']:
                        sessions.append({
                            'session_id': session.SessionId,
                            'username': session.pUserName or 'Unknown',
                            'domain': session.pDomainName or '',
                            'state': state,
                            'session_name': session.pSessionName or ''
                        })
                
                self.wtsapi32.WTSFreeMemoryExW(2, pSessionInfo, pCount.value)
        except Exception as e:
            print(f"Error enumerating sessions: {e}")
        
        return sessions

    def _get_state_string(self, state):
        states = {
            self.WTSActive: 'Active',
            self.WTSConnected: 'Connected',
            self.WTSConnectQuery: 'ConnectQuery',
            self.WTSShadow: 'Shadow',
            self.WTSDisconnected: 'Disconnected',
            self.WTSIdle: 'Idle',
            self.WTSListen: 'Listen',
            self.WTSReset: 'Reset',
            self.WTSDown: 'Down',
            self.WTSInit: 'Init'
        }
        return states.get(state, 'Unknown')

    def send_message_to_session(self, session_id, message):
        try:
            result = self.wtsapi32.WTSSendMessageW(
                self.WTS_CURRENT_SERVER_HANDLE,
                session_id,
                ctypes.c_wchar_p("管理员消息"),
                len("管理员消息") * 2,
                ctypes.c_wchar_p(message),
                len(message) * 2,
                0x40 | 0x1,
                0,
                ctypes.byref(wintypes.DWORD(0)),
                True
            )
            return result != 0
        except Exception as e:
            print(f"Error sending message: {e}")
            return False

    def show_message_box(self, message):
        try:
            self.user32.MessageBoxW(0, message, "服务器管理工具消息", 0x40 | 0x1)
            return True
        except Exception as e:
            print(f"Error showing message box: {e}")
            return False

session_manager = WindowsSessionManager()

def get_system_info():
    cpu_percent = psutil.cpu_percent(interval=0.1)
    memory = psutil.virtual_memory()
    memory_percent = memory.percent
    memory_used = memory.used
    memory_total = memory.total
    
    partitions = []
    for partition in psutil.disk_partitions():
        try:
            usage = psutil.disk_usage(partition.mountpoint)
            partitions.append({
                'device': partition.device,
                'mountpoint': partition.mountpoint,
                'fstype': partition.fstype,
                'total': usage.total,
                'used': usage.used,
                'free': usage.free,
                'percent': usage.percent
            })
        except PermissionError:
            continue
    
    return {
        'cpu_percent': cpu_percent,
        'memory_percent': memory_percent,
        'memory_used': memory_used,
        'memory_total': memory_total,
        'partitions': partitions,
        'timestamp': time.time()
    }

def get_process_list(sort_by='cpu_percent', reverse=True):
    processes = []
    for proc in psutil.process_iter(['pid', 'name', 'cpu_percent', 'memory_percent', 'status']):
        try:
            processes.append({
                'pid': proc.info['pid'],
                'name': proc.info['name'],
                'cpu_percent': proc.info['cpu_percent'] or 0,
                'memory_percent': proc.info['memory_percent'] or 0,
                'status': proc.info['status']
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    
    key_map = {
        'pid': 'pid',
        'name': 'name',
        'cpu_percent': 'cpu_percent',
        'memory_percent': 'memory_percent'
    }
    
    sort_key = key_map.get(sort_by, 'cpu_percent')
    processes.sort(key=lambda x: x[sort_key], reverse=reverse)
    
    return processes

def take_screenshot():
    try:
        screenshot = ImageGrab.grab()
        buffer = io.BytesIO()
        screenshot.save(buffer, format='PNG')
        buffer.seek(0)
        img_base64 = base64.b64encode(buffer.getvalue()).decode('utf-8')
        return f'data:image/png;base64,{img_base64}'
    except Exception as e:
        print(f"Error taking screenshot: {e}")
        return None

def background_system_monitor():
    cpu_history = []
    memory_history = []
    timestamps = []
    max_data_points = 60
    
    while True:
        try:
            system_info = get_system_info()
            
            current_time = datetime.now().strftime('%H:%M:%S')
            timestamps.append(current_time)
            cpu_history.append(system_info['cpu_percent'])
            memory_history.append(system_info['memory_percent'])
            
            if len(timestamps) > max_data_points:
                timestamps.pop(0)
                cpu_history.pop(0)
                memory_history.pop(0)
            
            socketio.emit('system_update', {
                'system_info': system_info,
                'cpu_history': cpu_history,
                'memory_history': memory_history,
                'timestamps': timestamps
            })
            
            processes = get_process_list()
            socketio.emit('process_update', {'processes': processes})
            
            sessions = session_manager.get_active_sessions()
            socketio.emit('sessions_update', {'sessions': sessions})
            
            socketio.sleep(1)
        except Exception as e:
            print(f"Error in background monitor: {e}")
            socketio.sleep(1)

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/api/screenshot')
def api_screenshot():
    screenshot = take_screenshot()
    if screenshot:
        return jsonify({'success': True, 'image': screenshot})
    return jsonify({'success': False, 'error': 'Failed to take screenshot'})

@app.route('/api/kill_process', methods=['POST'])
def api_kill_process():
    data = request.json
    pid = data.get('pid')
    if not pid:
        return jsonify({'success': False, 'error': 'PID is required'})
    
    try:
        proc = psutil.Process(pid)
        proc.terminate()
        return jsonify({'success': True, 'message': f'Process {pid} terminated'})
    except psutil.NoSuchProcess:
        return jsonify({'success': False, 'error': 'Process not found'})
    except psutil.AccessDenied:
        return jsonify({'success': False, 'error': 'Access denied'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/send_message', methods=['POST'])
def api_send_message():
    data = request.json
    message = data.get('message', '')
    session_id = data.get('session_id')
    
    if not message:
        return jsonify({'success': False, 'error': 'Message is required'})
    
    try:
        if session_id is not None:
            result = session_manager.send_message_to_session(session_id, message)
        else:
            result = session_manager.show_message_box(message)
        
        if result:
            chat_messages.append({
                'sender': 'admin',
                'message': message,
                'timestamp': datetime.now().strftime('%H:%M:%S')
            })
            socketio.emit('chat_message', {
                'sender': 'admin',
                'message': message,
                'timestamp': datetime.now().strftime('%H:%M:%S')
            })
            return jsonify({'success': True, 'message': 'Message sent'})
        else:
            return jsonify({'success': False, 'error': 'Failed to send message'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@socketio.on('connect')
def handle_connect():
    print(f'Client connected: {request.sid}')
    active_users[request.sid] = {
        'connected_at': datetime.now()
    }
    emit('connection_status', {'status': 'connected'})
    
    if chat_messages:
        emit('chat_history', {'messages': chat_messages[-50:]})

@socketio.on('disconnect')
def handle_disconnect():
    print(f'Client disconnected: {request.sid}')
    if request.sid in active_users:
        del active_users[request.sid]

@socketio.on('get_screenshot')
def handle_screenshot():
    screenshot = take_screenshot()
    emit('screenshot_result', {'image': screenshot})

@socketio.on('send_chat_message')
def handle_chat_message(data):
    message = data.get('message', '')
    if message:
        chat_messages.append({
            'sender': 'admin',
            'message': message,
            'timestamp': datetime.now().strftime('%H:%M:%S')
        })
        socketio.emit('chat_message', {
            'sender': 'admin',
            'message': message,
            'timestamp': datetime.now().strftime('%H:%M:%S')
        })
        
        try:
            session_manager.show_message_box(f"管理员消息: {message}")
        except:
            pass

@socketio.on('kill_process')
def handle_kill_process(data):
    pid = data.get('pid')
    if pid:
        try:
            proc = psutil.Process(pid)
            proc.terminate()
            emit('kill_result', {'success': True, 'pid': pid})
        except Exception as e:
            emit('kill_result', {'success': False, 'error': str(e), 'pid': pid})

@socketio.on('sort_processes')
def handle_sort_processes(data):
    sort_by = data.get('sort_by', 'cpu_percent')
    reverse = data.get('reverse', True)
    processes = get_process_list(sort_by, reverse)
    emit('process_update', {'processes': processes})

if __name__ == '__main__':
    socketio.start_background_task(background_system_monitor)
    
    print(f"Server Management Tool starting on port 31299...")
    print(f"Open your browser and visit: http://localhost:31299")
    socketio.run(app, host='0.0.0.0', port=31299, debug=False)
