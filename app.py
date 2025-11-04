#!/usr/bin/env python3
"""
Professional Network Monitoring Dashboard
EX4300 Switch Monitoring with System Statistics
"""

from flask import Flask, render_template, request, jsonify, session
from flask_socketio import SocketIO, emit
from datetime import datetime, timedelta
import json
import os
import psutil
import subprocess
import threading
import time
import hashlib
import secrets
from functools import wraps
import requests
import socket

app = Flask(__name__)
app.config['SECRET_KEY'] = secrets.token_hex(32)
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# Configuration
CONFIG = {
    'users': {
        'admin': hashlib.sha256('admin123'.encode()).hexdigest(),
        'user': hashlib.sha256('user123'.encode()).hexdigest()
    },
    'log_file': 'network_monitor.log',
    'log_retention_days': 30,
    'telegram_enabled': False,
    'telegram_bot_token': '',
    'telegram_chat_id': '',
    'ping_host': '8.8.8.8',
    # SSH Connection Settings for EX4300
    'ssh_enabled': True,
    'switch_ip': '192.168.1.1',  # EX4300 IP manzili
    'switch_port': 22,
    'switch_username': 'admin',  # Switch username
    'switch_password': 'password',  # Switch password
    'ssh_timeout': 10,
    'switch_commands': {
        'vlan_table': 'show ethernet-switching table vlan-id {}',
        'all_mac': 'show ethernet-switching table',
        'interfaces': 'show interfaces terse',
        'vlans': 'show vlans',
        'system': 'show system uptime',
        'version': 'show version',
        'chassis': 'show chassis hardware',
        'alarms': 'show chassis alarms',
        'poe': 'show poe interface',
        'lldp': 'show lldp neighbors',
        'arp': 'show arp',
        'route': 'show route summary'
    }
}

# SSH Connection pool
ssh_client = None
ssh_lock = threading.Lock()

# Store active sessions
active_sessions = {}
command_logs = []

def log_command(username, command, result, status='success'):
    """Log commands to file and memory"""
    log_entry = {
        'timestamp': datetime.now().isoformat(),
        'username': username,
        'command': command,
        'result': result[:500] if result else 'N/A',
        'status': status
    }
    command_logs.append(log_entry)
    
    # Write to file
    with open(CONFIG['log_file'], 'a') as f:
        f.write(json.dumps(log_entry) + '\n')
    
    # Send to Telegram if enabled
    if CONFIG['telegram_enabled']:
        send_telegram_notification(log_entry)
    
    # Keep only last 1000 entries in memory
    if len(command_logs) > 1000:
        command_logs.pop(0)

def send_telegram_notification(log_entry):
    """Send notification to Telegram group"""
    try:
        if CONFIG['telegram_bot_token'] and CONFIG['telegram_chat_id']:
            message = f"🔔 Network Monitor Activity\n\n"
            message += f"👤 User: {log_entry['username']}\n"
            message += f"⌨️ Command: {log_entry['command']}\n"
            message += f"📊 Status: {log_entry['status']}\n"
            message += f"🕐 Time: {log_entry['timestamp']}"
            
            url = f"https://api.telegram.org/bot{CONFIG['telegram_bot_token']}/sendMessage"
            requests.post(url, json={'chat_id': CONFIG['telegram_chat_id'], 'text': message}, timeout=5)
    except:
        pass

def cleanup_old_logs():
    """Remove logs older than retention period"""
    try:
        if not os.path.exists(CONFIG['log_file']):
            return
        
        cutoff_date = datetime.now() - timedelta(days=CONFIG['log_retention_days'])
        temp_file = CONFIG['log_file'] + '.tmp'
        
        with open(CONFIG['log_file'], 'r') as infile, open(temp_file, 'w') as outfile:
            for line in infile:
                try:
                    entry = json.loads(line)
                    log_time = datetime.fromisoformat(entry['timestamp'])
                    if log_time > cutoff_date:
                        outfile.write(line)
                except:
                    continue
        
        os.replace(temp_file, CONFIG['log_file'])
    except Exception as e:
        print(f"Log cleanup error: {e}")

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'username' not in session:
            return jsonify({'error': 'Authentication required'}), 401
        return f(*args, **kwargs)
    return decorated_function

def get_system_stats():
    """Get Ubuntu system statistics"""
    try:
        cpu_percent = psutil.cpu_percent(interval=1)
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage('/')
        net_io = psutil.net_io_counters()
        
        # Network interfaces
        interfaces = []
        for iface, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                if addr.family == 2:  # IPv4
                    interfaces.append({'name': iface, 'ip': addr.address})
        
        return {
            'cpu': {
                'percent': cpu_percent,
                'count': psutil.cpu_count()
            },
            'memory': {
                'total': memory.total,
                'used': memory.used,
                'percent': memory.percent,
                'available': memory.available
            },
            'disk': {
                'total': disk.total,
                'used': disk.used,
                'free': disk.free,
                'percent': disk.percent
            },
            'network': {
                'bytes_sent': net_io.bytes_sent,
                'bytes_recv': net_io.bytes_recv,
                'packets_sent': net_io.packets_sent,
                'packets_recv': net_io.packets_recv
            },
            'interfaces': interfaces,
            'uptime': time.time() - psutil.boot_time()
        }
    except Exception as e:
        return {'error': str(e)}

def ping_host(host):
    """Ping host and return status"""
    try:
        result = subprocess.run(['ping', '-c', '1', '-W', '1', host], 
                              capture_output=True, text=True, timeout=2)
        return result.returncode == 0
    except:
        return False

def execute_switch_command(command):
    """Execute switch command via SSH on real EX4300"""
    if not CONFIG['ssh_enabled']:
        return "SSH is disabled. Enable it in configuration."
    
    try:
        import paramiko
        
        with ssh_lock:
            # Create SSH client
            ssh = paramiko.SSHClient()
            ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            
            # Connect to switch
            ssh.connect(
                hostname=CONFIG['switch_ip'],
                port=CONFIG['switch_port'],
                username=CONFIG['switch_username'],
                password=CONFIG['switch_password'],
                timeout=CONFIG['ssh_timeout'],
                look_for_keys=False,
                allow_agent=False
            )
            
            # Execute command
            # For Juniper EX4300, we need to enter CLI mode
            stdin, stdout, stderr = ssh.exec_command(command)
            
            # Read output
            result = stdout.read().decode('utf-8', errors='ignore')
            error = stderr.read().decode('utf-8', errors='ignore')
            
            # Close connection
            ssh.close()
            
            if error and 'syntax error' in error.lower():
                return f"Command error: {error}\n\nOutput: {result}"
            
            return result if result else error
            
    except ImportError:
        return """ERROR: paramiko library not installed.
Install it with: pip install paramiko

For demo mode, disable SSH in settings."""
    
    except paramiko.AuthenticationException:
        return f"""Authentication failed!
Check credentials:
- IP: {CONFIG['switch_ip']}
- Username: {CONFIG['switch_username']}
- Password: ***"""
    
    except paramiko.SSHException as e:
        return f"SSH connection error: {str(e)}"
    
    except socket.timeout:
        return f"Connection timeout to {CONFIG['switch_ip']}:{CONFIG['switch_port']}"
    
    except socket.error as e:
        return f"Network error: {str(e)}\nCheck if switch IP {CONFIG['switch_ip']} is reachable"
    
    except Exception as e:
        return f"Error executing command: {str(e)}"

@app.route('/')
def index():
    if 'username' not in session:
        return render_template('login.html')
    return render_template('dashboard.html')

@app.route('/login', methods=['POST'])
def login():
    data = request.json
    username = data.get('username')
    password = data.get('password')
    
    password_hash = hashlib.sha256(password.encode()).hexdigest()
    
    if username in CONFIG['users'] and CONFIG['users'][username] == password_hash:
        session['username'] = username
        session['login_time'] = datetime.now().isoformat()
        session_id = secrets.token_hex(16)
        active_sessions[username] = {'login_time': datetime.now(), 'session_id': session_id}
        
        log_command(username, 'LOGIN', 'User logged in successfully', 'success')
        return jsonify({'success': True, 'username': username})
    
    return jsonify({'success': False, 'error': 'Invalid credentials'}), 401

@app.route('/logout', methods=['POST'])
@login_required
def logout():
    username = session.get('username')
    log_command(username, 'LOGOUT', 'User logged out', 'info')
    session.clear()
    return jsonify({'success': True})

@app.route('/api/execute', methods=['POST'])
@login_required
def execute_command():
    data = request.json
    command = data.get('command', '')
    username = session.get('username')
    
    if not command:
        return jsonify({'error': 'No command provided'}), 400
    
    result = execute_switch_command(command)
    log_command(username, command, result, 'success')
    
    return jsonify({'success': True, 'result': result})

@app.route('/api/vlan/<vlan_id>')
@login_required
def get_vlan(vlan_id):
    username = session.get('username')
    command = CONFIG['switch_commands']['vlan_table'].format(vlan_id)
    result = execute_switch_command(command)
    log_command(username, command, result, 'success')
    return jsonify({'success': True, 'result': result})

@app.route('/api/logs')
@login_required
def get_logs():
    return jsonify({'logs': command_logs[-100:]})

@app.route('/api/config', methods=['GET', 'POST'])
@login_required
def config():
    if request.method == 'POST':
        data = request.json
        if 'telegram_enabled' in data:
            CONFIG['telegram_enabled'] = data['telegram_enabled']
        if 'telegram_bot_token' in data:
            CONFIG['telegram_bot_token'] = data['telegram_bot_token']
        if 'telegram_chat_id' in data:
            CONFIG['telegram_chat_id'] = data['telegram_chat_id']
        if 'ping_host' in data:
            CONFIG['ping_host'] = data['ping_host']
        if 'ssh_enabled' in data:
            CONFIG['ssh_enabled'] = data['ssh_enabled']
        if 'switch_ip' in data:
            CONFIG['switch_ip'] = data['switch_ip']
        if 'switch_port' in data:
            CONFIG['switch_port'] = int(data['switch_port'])
        if 'switch_username' in data:
            CONFIG['switch_username'] = data['switch_username']
        if 'switch_password' in data:
            CONFIG['switch_password'] = data['switch_password']
        if 'ssh_timeout' in data:
            CONFIG['ssh_timeout'] = int(data['ssh_timeout'])
        
        return jsonify({'success': True})
    
    return jsonify({
        'telegram_enabled': CONFIG['telegram_enabled'],
        'telegram_configured': bool(CONFIG['telegram_bot_token'] and CONFIG['telegram_chat_id']),
        'ping_host': CONFIG['ping_host'],
        'ssh_enabled': CONFIG['ssh_enabled'],
        'switch_ip': CONFIG['switch_ip'],
        'switch_port': CONFIG['switch_port'],
        'switch_username': CONFIG['switch_username'],
        'ssh_timeout': CONFIG['ssh_timeout']
    })

def background_monitor():
    """Background thread for continuous monitoring"""
    while True:
        try:
            # Send system stats
            stats = get_system_stats()
            socketio.emit('system_stats', stats)
            
            # Ping test
            ping_result = ping_host(CONFIG['ping_host'])
            socketio.emit('ping_status', {
                'host': CONFIG['ping_host'],
                'status': 'online' if ping_result else 'offline',
                'timestamp': datetime.now().isoformat()
            })
            
            time.sleep(2)
        except Exception as e:
            print(f"Monitor error: {e}")
            time.sleep(5)

@socketio.on('connect')
def handle_connect():
    if 'username' in session:
        emit('connected', {'username': session['username']})

@socketio.on('disconnect')
def handle_disconnect():
    pass

if __name__ == '__main__':
    # Cleanup old logs on startup
    cleanup_old_logs()
    
    # Start background monitoring thread
    monitor_thread = threading.Thread(target=background_monitor, daemon=True)
    monitor_thread.start()
    
    # Schedule daily log cleanup
    def daily_cleanup():
        while True:
            time.sleep(86400)  # 24 hours
            cleanup_old_logs()
    
    cleanup_thread = threading.Thread(target=daily_cleanup, daemon=True)
    cleanup_thread.start()
    
    print("🚀 Network Monitor Dashboard starting...")
    print("📡 Access: http://localhost:5000")
    print("👤 Default login: admin/admin123")
    
    socketio.run(app, host='0.0.0.0', port=5000, debug=False)
