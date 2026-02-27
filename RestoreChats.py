import os
import json
import http.server
import socketserver
from pathlib import Path
import sys
import threading

# Configuration
PORT = 8000
# Handle PyInstaller temporary directory where the bundled HTML files are extracted
if hasattr(sys, '_MEIPASS'):
    DIRECTORY = sys._MEIPASS
else:
    DIRECTORY = os.path.dirname(os.path.abspath(__file__))

# Dynamically resolve paths for any user executing the tool
USER_HOME = Path.home()
BRAIN_DIR = USER_HOME / ".gemini" / "antigravity" / "brain"
CONVERSATIONS_DIR = USER_HOME / ".gemini" / "antigravity" / "conversations"

class ChatRestorerHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        # Mute logs. In a windowed PyInstaller app, sys.stderr is None, 
        # so attempting to log the HTTP requests will crash the entire server!
        pass

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=DIRECTORY, **kwargs)

    def _set_headers(self, status=200, content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-type", content_type)
        self.end_headers()

    def do_GET(self):
        # Serve API for getting broken chats
        if self.path == '/api/broken_chats':
            self.handle_get_broken_chats()
        elif self.path.startswith('/api/chat_details'):
            self.handle_get_chat_details()
        else:
            # Fallback to serving static files (index.html, styles.css, app.js)
            super().do_GET()

    def do_POST(self):
        # Serve API to perform the hijack
        if self.path == '/api/hijack':
            self.handle_post_hijack()
        elif self.path == '/api/delete_unrecoverable':
            self.handle_post_delete()
        elif self.path == '/api/shutdown':
            self.handle_post_shutdown()
        else:
            self.send_error(404, "Endpoint not found.")

    def handle_post_shutdown(self):
        """Gracefully shuts down the Python web server so the terminal/process exits."""
        self._set_headers()
        self.wfile.write(json.dumps({"success": True, "message": "Server shutting down..."}).encode('utf-8'))
        # Needs to be threaded so we can return the HTTP response before the server literally dies
        threading.Thread(target=self.server.shutdown, daemon=True).start()

    def handle_post_delete(self):
        """Permanently deletes a broken chat's brain folder."""
        import shutil
        content_length = int(self.headers['Content-Length'])
        post_data = self.rfile.read(content_length)
        data = json.loads(post_data.decode('utf-8'))
        
        convo_id = data.get("conversation_id")
        if not convo_id:
            self._set_headers(400)
            self.wfile.write(json.dumps({"error": "No conversation_id provided", "success": False}).encode())
            return
            
        convo_dir = BRAIN_DIR / convo_id
        if convo_dir.exists():
            try:
                shutil.rmtree(convo_dir)
                self._set_headers()
                self.wfile.write(json.dumps({"success": True, "message": "Chat permanently deleted."}).encode('utf-8'))
            except Exception as e:
                self._set_headers(500)
                self.wfile.write(json.dumps({"error": f"Failed to delete folder: {str(e)}", "success": False}).encode('utf-8'))
        else:
            self._set_headers(404)
            self.wfile.write(json.dumps({"error": "Chat folder not found.", "success": False}).encode('utf-8'))

    def extract_title(self, convo_dir):
        # First try implementation_plan.md
        for md_file in ["implementation_plan.md", "task.md"]:
            fpath = convo_dir / md_file
            if fpath.exists():
                try:
                    with open(fpath, 'r', encoding='utf-8') as f:
                        for line in f:
                            if line.startswith('# '):
                                return line.strip('# ').strip()
                except Exception:
                    pass
        return f"Unknown Topic ({convo_dir.name[:8]}...)"

    def handle_get_broken_chats(self):
        """Scans the brain folder to list all recover-able conversations."""
        chats = []
        if not BRAIN_DIR.exists():
            self._set_headers(404)
            self.wfile.write(json.dumps({"error": "Brain directory not found."}).encode())
            return

        for convo_dir in BRAIN_DIR.iterdir():
            if convo_dir.is_dir():
                convo_id = convo_dir.name
                title = self.extract_title(convo_dir)
                
                # Check if a .pb file even exists for it
                pb_file = CONVERSATIONS_DIR / f"{convo_id}.pb"
                
                # Fetch timestamp safely
                mod_time = 0
                try:
                    logs_dir = convo_dir / ".system_generated" / "logs"
                    overview_file = logs_dir / "overview.txt"
                    if overview_file.exists():
                        mod_time = overview_file.stat().st_mtime
                    else:
                        mod_time = convo_dir.stat().st_mtime
                except Exception:
                    mod_time = 0
                
                chats.append({
                    "id": convo_id,
                    "title": title,
                    "timestamp": mod_time,
                    "has_pb": pb_file.exists()
                })
        
        # Sort chats primarily by timestamp (newest first)
        chats.sort(key=lambda x: x["timestamp"], reverse=True)
        
        self._set_headers()
        self.wfile.write(json.dumps(chats).encode('utf-8'))

    def handle_get_chat_details(self):
        """Returns the raw markdown files for a selected conversation to preview."""
        from urllib.parse import urlparse, parse_qs
        query_components = parse_qs(urlparse(self.path).query)
        convo_id = query_components.get("id", [""])[0]
        
        convo_dir = BRAIN_DIR / convo_id
        if not convo_dir.exists():
            self._set_headers(404)
            self.wfile.write(json.dumps({"error": "Chat not found"}).encode())
            return
            
        details = ""
        for md_file in ["implementation_plan.md", "task.md", "walkthrough.md"]:
            fpath = convo_dir / md_file
            if fpath.exists():
                try:
                    with open(fpath, 'r', encoding='utf-8') as f:
                        details += f"## {md_file.upper()}\n\n"
                        details += f.read() + "\n\n---\n\n"
                except Exception:
                    pass
        
        self._set_headers()
        self.wfile.write(json.dumps({"content": details if details else "No markdown artifacts found."}).encode('utf-8'))

    def handle_post_hijack(self):
        """Forcefully overwrites the newest .pb file with the broken one."""
        content_length = int(self.headers['Content-Length'])
        post_data = self.rfile.read(content_length)
        
        try:
            data = json.loads(post_data.decode('utf-8'))
            broken_id = data.get("conversation_id")
            
            if not broken_id:
                raise ValueError("Missing conversation_id")

            source_pb = CONVERSATIONS_DIR / f"{broken_id}.pb"
            
            if not source_pb.exists():
                raise FileNotFoundError(f"Source file {source_pb.name} does not exist.")

            # 1. Find the newest .pb file (the "New Chat" the user just created)
            pb_files = list(CONVERSATIONS_DIR.glob("*.pb"))
            if not pb_files:
                raise FileNotFoundError("No active conversations found to hijack.")
            
            # Sort by modification time to find the newest
            pb_files.sort(key=lambda x: x.stat().st_mtime, reverse=True)
            target_pb = pb_files[0]
            
            # Make sure we aren't trying to overwrite itself
            if target_pb.name == source_pb.name:
                raise ValueError("The most recent conversation IS the broken conversation. Please create a fresh 'New Chat' in the IDE first!")

            # 2. Overwrite the target with the source data
            with open(source_pb, 'rb') as f_src:
                broken_data = f_src.read()
                
            with open(target_pb, 'wb') as f_dst:
                f_dst.write(broken_data)

            response = {
                "success": True,
                "message": f"Successfully hijacked {target_pb.name} with data from {source_pb.name}. Please restart Antigravity IDE!",
                "target_hijacked": target_pb.name
            }
            
            self._set_headers()
            self.wfile.write(json.dumps(response).encode('utf-8'))

        except Exception as e:
            self._set_headers(500)
            self.wfile.write(json.dumps({"error": str(e), "success": False}).encode('utf-8'))

if __name__ == "__main__":
    import threading
    import webbrowser

    port = PORT
    for i in range(10):
        try:
            with socketserver.TCPServer(("", port), ChatRestorerHandler) as httpd:
                # Removed print statements for windowed PyInstaller compatibility
                # Automatically open the browser for the user!
                threading.Timer(0.5, lambda p=port: webbrowser.open(f"http://localhost:{p}")).start()
                httpd.serve_forever()
            break
        except OSError as e:
            if "usage of each socket address" in str(e) or getattr(e, 'winerror', 0) == 10048:
                port += 1
            else:
                raise
