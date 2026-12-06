"""Fake DeepSeek-compatible endpoint for the Enjaz Comprehensive Test: answers every call and counts it (GET /count)."""
import json, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
N = {'calls': 0}; L = threading.Lock()
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(N).encode())
    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length') or 0))
        with L: N['calls'] += 1
        body = {'id': 'kt', 'object': 'chat.completion', 'choices': [{'index': 0, 'finish_reason': 'stop',
                'message': {'role': 'assistant', 'content': 'رد تجريبي من خدمة وهمية'}}], 'usage': {'total_tokens': 10}}
        b = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b)))
        self.end_headers(); self.wfile.write(b)
ThreadingHTTPServer(('127.0.0.1', 9099), H).serve_forever()
