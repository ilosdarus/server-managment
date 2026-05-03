import os
import psutil
import time
import threading
import base64
import io
import queue
from datetime import datetime
from flask import Flask, render_template, jsonify, request
from flask_socketio import SocketIO, emit
from PIL import ImageGrab
import ctypes
from ctypes import wintypes

try:
    import tkinter as tk
    from tkinter import scrolledtext
    TKINTER_AVAILABLE = True
except ImportError:
    TKINTER_AVAILABLE = False

app = Flask(__name__)
app.config['SECRET_KEY'] = 'server-management-secret-key-2024'
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading', logger=False, engineio_logger=False, ping_timeout=60, ping_interval=25)

chat_messages = []
active_users = {}
chat_queue = queue.Queue()

cached_processes = []
process_cache_time = 0
PROCESS_CACHE_DURATION = 2.0

class WindowsSessionManager:
    def __init__(self):
        self.wtsapi32 = ctypes.windll.wtsapi32
        self.user32 = ctypes.windll.user32
        
        self.WTS_CURRENT_SERVER_HANDLE = wintypes.HANDLE(0)
        self.WTS_CONNECTSTATE_CLASS = ctypes.c_int
        self.WTSActive = 0
        self.WTSConnected = 1
        self.WTSDisconnected = 4
        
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
        except:
            pass
        
        return sessions

    def _get_state_string(self, state):
        states = {
            self.WTSActive: 'Active',
            self.WTSConnected: 'Connected',
            self.WTSDisconnected: 'Disconnected',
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
        except:
            return False

    def show_message_box(self, message):
        try:
            self.user32.MessageBoxW(0, message, "服务器管理工具消息", 0x40 | 0x1)
            return True
        except:
            return False

session_manager = WindowsSessionManager()

psutil.cpu_percent(interval=0.1)

def get_system_info():
    try:
        cpu_percent = psutil.cpu_percent(interval=None)
        if cpu_percent is None:
            cpu_percent = 0
    except:
        cpu_percent = 0
    
    try:
        memory = psutil.virtual_memory()
        memory_percent = memory.percent
        memory_used = memory.used
        memory_total = memory.total
    except:
        memory_percent = 0
        memory_used = 0
        memory_total = 0
    
    return {
        'cpu_percent': cpu_percent,
        'memory_percent': memory_percent,
        'memory_used': memory_used,
        'memory_total': memory_total,
        'timestamp': time.time()
    }

def get_disk_info():
    partitions = []
    try:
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
            except (PermissionError, OSError):
                continue
    except:
        pass
    return partitions

def get_process_list_fast():
    global cached_processes, process_cache_time
    
    current_time = time.time()
    
    if current_time - process_cache_time < PROCESS_CACHE_DURATION and cached_processes:
        return cached_processes
    
    processes = []
    try:
        for proc in psutil.process_iter(['pid', 'name', 'cpu_percent', 'memory_percent', 'status']):
            try:
                info = proc.info
                if info['pid'] == 0:
                    continue
                processes.append({
                    'pid': info['pid'],
                    'name': info['name'],
                    'cpu_percent': info['cpu_percent'] or 0,
                    'memory_percent': info['memory_percent'] or 0,
                    'status': info['status']
                })
            except:
                continue
    except:
        pass
    
    cached_processes = processes
    process_cache_time = current_time
    return processes

def take_screenshot():
    try:
        screenshot = ImageGrab.grab()
        buffer = io.BytesIO()
        screenshot.save(buffer, format='PNG')
        buffer.seek(0)
        img_base64 = base64.b64encode(buffer.getvalue()).decode('utf-8')
        return f'data:image/png;base64,{img_base64}'
    except:
        return None

cpu_history = []
memory_history = []
timestamps = []
max_data_points = 60

disk_info_cache = []
disk_cache_time = 0
DISK_CACHE_DURATION = 5.0

def background_system_monitor():
    global cpu_history, memory_history, timestamps, disk_info_cache, disk_cache_time
    
    process_counter = 0
    disk_counter = 0
    
    while True:
        try:
            loop_start = time.time()
            
            system_info = get_system_info()
            
            current_time = datetime.now().strftime('%H:%M:%S')
            timestamps.append(current_time)
            cpu_history.append(system_info['cpu_percent'])
            memory_history.append(system_info['memory_percent'])
            
            if len(timestamps) > max_data_points:
                timestamps.pop(0)
                cpu_history.pop(0)
                memory_history.pop(0)
            
            try:
                socketio.emit('system_update', {
                    'system_info': system_info,
                    'cpu_history': list(cpu_history),
                    'memory_history': list(memory_history),
                    'timestamps': list(timestamps)
                })
            except:
                pass
            
            process_counter += 1
            if process_counter >= 2:
                process_counter = 0
                processes = get_process_list_fast()
                try:
                    socketio.emit('process_update', {'processes': processes})
                except:
                    pass
            
            disk_counter += 1
            if disk_counter >= 5:
                disk_counter = 0
                current_time_disk = time.time()
                if current_time_disk - disk_cache_time >= DISK_CACHE_DURATION:
                    disk_info_cache = get_disk_info()
                    disk_cache_time = current_time_disk
                
                try:
                    socketio.emit('disk_update', {'partitions': disk_info_cache})
                except:
                    pass
            
            try:
                sessions = session_manager.get_active_sessions()
                socketio.emit('sessions_update', {'sessions': sessions})
            except:
                pass
            
            elapsed = time.time() - loop_start
            sleep_time = max(0.02, 1.0 - elapsed)
            time.sleep(sleep_time)
            
        except Exception as e:
            time.sleep(0.5)

class ChatWindow:
    def __init__(self):
        self.root = None
        self.chat_display = None
        self.input_entry = None
        self.running = False
        
    def create_window(self):
        if not TKINTER_AVAILABLE:
            print("Tkinter not available, backend chat window disabled")
            return
        
        self.root = tk.Tk()
        self.root.title("服务器管理工具 - 后端聊天界面")
        self.root.geometry("500x600")
        self.root.configure(bg='#2d2d2d')
        
        header = tk.Label(self.root, text="💬 后端聊天界面", font=('Arial', 14, 'bold'), 
                          bg='#2d2d2d', fg='#00d4ff')
        header.pack(pady=10)
        
        info_label = tk.Label(self.root, text="在此回复消息会发送到前端网页", 
                              font=('Arial', 9), bg='#2d2d2d', fg='#888')
        info_label.pack(pady=(0, 10))
        
        self.chat_display = scrolledtext.ScrolledText(self.root, width=60, height=25, 
                                                        bg='#1e1e1e', fg='#e0e0e0', 
                                                        font=('Consolas', 10))
        self.chat_display.pack(padx=10, pady=5)
        self.chat_display.config(state=tk.DISABLED)
        
        self.chat_display.tag_configure('admin', foreground='#00ff88')
        self.chat_display.tag_configure('user', foreground='#00d4ff')
        self.chat_display.tag_configure('system', foreground='#ffaa00')
        self.chat_display.tag_configure('time', foreground='#666666')
        
        input_frame = tk.Frame(self.root, bg='#2d2d2d')
        input_frame.pack(fill=tk.X, padx=10, pady=10)
        
        self.input_entry = tk.Entry(input_frame, bg='#1e1e1e', fg='#e0e0e0', 
                                     font=('Consolas', 10), insertbackground='white')
        self.input_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.input_entry.bind('<Return>', lambda e: self.send_message())
        
        send_btn = tk.Button(input_frame, text="发送", command=self.send_message,
                             bg='#00d4ff', fg='white', font=('Arial', 10, 'bold'),
                             relief=tk.FLAT, padx=15)
        send_btn.pack(side=tk.RIGHT, padx=(10, 0))
        
        self.add_message("system", "系统", "聊天界面已启动。前端发送的消息会显示在这里。")
        
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        
        self.running = True
        self.check_queue()
        
    def add_message(self, sender_type, sender, message):
        if self.chat_display is None:
            return
        
        timestamp = datetime.now().strftime('%H:%M:%S')
        
        self.chat_display.config(state=tk.NORMAL)
        
        self.chat_display.insert(tk.END, f"[{timestamp}] ", 'time')
        
        if sender_type == 'admin':
            self.chat_display.insert(tk.END, f"前端管理员", 'admin')
        elif sender_type == 'user':
            self.chat_display.insert(tk.END, f"后端", 'user')
        else:
            self.chat_display.insert(tk.END, f"[{sender}]", 'system')
        
        self.chat_display.insert(tk.END, f": {message}\n")
        
        self.chat_display.see(tk.END)
        self.chat_display.config(state=tk.DISABLED)
        
    def send_message(self):
        if self.input_entry is None:
            return
        
        message = self.input_entry.get().strip()
        if not message:
            return
        
        self.input_entry.delete(0, tk.END)
        
        self.add_message('user', '后端', message)
        
        chat_msg = {
            'sender': 'user',
            'message': message,
            'timestamp': datetime.now().strftime('%H:%M:%S')
        }
        chat_messages.append(chat_msg)
        
        try:
            socketio.emit('chat_message', chat_msg)
        except:
            pass
        
    def check_queue(self):
        if not self.running:
            return
        
        try:
            while True:
                try:
                    msg = chat_queue.get_nowait()
                    self.add_message('admin', '前端', msg['message'])
                except queue.Empty:
                    break
        except:
            pass
        
        if self.root:
            self.root.after(100, self.check_queue)
        
    def on_close(self):
        self.running = False
        if self.root:
            self.root.destroy()
        
    def run(self):
        if TKINTER_AVAILABLE:
            self.create_window()
            if self.root:
                self.root.mainloop()

chat_window = ChatWindow()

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
    except:
        return jsonify({'success': False, 'error': 'Unknown error'})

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
            chat_msg = {
                'sender': 'admin',
                'message': message,
                'timestamp': datetime.now().strftime('%H:%M:%S')
            }
            chat_messages.append(chat_msg)
            chat_queue.put(chat_msg)
            
            socketio.emit('chat_message', chat_msg)
            return jsonify({'success': True, 'message': 'Message sent'})
        else:
            return jsonify({'success': False, 'error': 'Failed to send message'})
    except:
        return jsonify({'success': False, 'error': 'Unknown error'})

@socketio.on('connect')
def handle_connect():
    active_users[request.sid] = {
        'connected_at': datetime.now()
    }
    emit('connection_status', {'status': 'connected'})
    
    initial_disk = get_disk_info()
    disk_info_cache = initial_disk
    disk_cache_time = time.time()
    
    emit('initial_data', {
        'cpu_history': list(cpu_history),
        'memory_history': list(memory_history),
        'timestamps': list(timestamps),
        'system_info': get_system_info(),
        'processes': get_process_list_fast(),
        'partitions': initial_disk,
        'sessions': session_manager.get_active_sessions()
    })
    
    if chat_messages:
        emit('chat_history', {'messages': list(chat_messages[-50:])})

@socketio.on('disconnect')
def handle_disconnect():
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
        chat_msg = {
            'sender': 'admin',
            'message': message,
            'timestamp': datetime.now().strftime('%H:%M:%S')
        }
        chat_messages.append(chat_msg)
        chat_queue.put(chat_msg)
        
        socketio.emit('chat_message', chat_msg)
        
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

def run_flask():
    print(f"Server Management Tool starting on port 31299...")
    print(f"Open your browser and visit: http://localhost:31299")
    socketio.run(app, host='0.0.0.0', port=31299, debug=False, use_reloader=False, allow_unsafe_werkzeug=True)

if __name__ == '__main__':
    disk_info_cache = get_disk_info()
    disk_cache_time = time.time()
    
    get_process_list_fast()
    
    monitor_thread = threading.Thread(target=background_system_monitor)
    monitor_thread.daemon = True
    monitor_thread.start()
    
    flask_thread = threading.Thread(target=run_flask)
    flask_thread.daemon = True
    flask_thread.start()
    
    if TKINTER_AVAILABLE:
        chat_window.run()
    else:
        print("Tkinter not available. Running without backend chat window.")
        while True:
            time.sleep(1)
