'''
Log capture utility for KRR Air Gas Middleware Dashboard
Provides real-time log streaming to dashboard terminal
'''

import os
import threading
from datetime import datetime
from io import StringIO

from logging_utils import dated_log_path, cleanup_old_dated_logs


class DashboardLogCapture:
    '''Capture stdout/stderr and save to a per-day dated file for dashboard display.'''

    def __init__(self, log_file=None):
        from config import BASE_DIR
        if log_file is None:
            log_file = str(BASE_DIR / 'logs' / 'dashboard_operations.log')
        # base_file is the undated name; log_file is the active dated file for today.
        self._base_file = log_file
        self._current_day = datetime.now().strftime('%Y-%m-%d')
        self.log_file = dated_log_path(self._base_file, self._current_day)
        self.original_stdout = None
        self.original_stderr = None
        self.log_buffer = StringIO()
        self._lock = threading.Lock()

        os.makedirs(os.path.dirname(self.log_file), exist_ok=True)
        cleanup_old_dated_logs(os.path.dirname(self._base_file))

    def _roll_if_needed(self):
        '''Point self.log_file at today's dated file, pruning old ones on date change.'''
        today = datetime.now().strftime('%Y-%m-%d')
        if today != self._current_day:
            self._current_day = today
            self.log_file = dated_log_path(self._base_file, today)
            cleanup_old_dated_logs(os.path.dirname(self._base_file))

    def _append_line(self, entry):
        line = entry.rstrip('\n') + '\n'
        with self._lock:
            self._roll_if_needed()
            try:
                with open(self.log_file, 'a', encoding='utf-8') as handle:
                    handle.write(line)
            except Exception:
                pass
            # NOTE: do NOT also buffer lines in memory. Every log line from every
            # module/thread is routed here (incl. the automation loops that log
            # continuously), so an in-memory buffer grows without bound and leaks
            # gigabytes of RAM over a long-running session. All reads come from the
            # log FILE via get_recent_logs(), so the file is the single source.

    def write_log(self, message):
        '''Write message to log file with timestamp.'''
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        self._append_line(f'[{timestamp}] {message}')

    def write_raw(self, line):
        '''Write a raw line to log file (no extra timestamp added).'''
        self._append_line(line)

    def get_recent_logs(self, lines=100):
        '''Get last N lines from the log file WITHOUT reading the whole file.

        The old implementation did handle.readlines() — reading the ENTIRE file
        into RAM just to return the last N lines. The dashboard polls this every
        ~2 seconds, so once a log file grows to GBs (which happens without
        rotation) it would read gigabytes into memory every couple of seconds —
        the main cause of the multi-GB RAM spike and constant disk thrashing on
        the client. Instead we seek to the end and read only the last ~256 KB.
        '''
        try:
            import os as _os
            self._roll_if_needed()  # read TODAY's dated file
            tail_bytes = 262144  # 256 KB is far more than ~100 lines
            size = _os.path.getsize(self.log_file)
            with open(self.log_file, 'rb') as handle:
                if size > tail_bytes:
                    handle.seek(-tail_bytes, _os.SEEK_END)
                    handle.readline()  # discard the partial first line
                data = handle.read()
            text = data.decode('utf-8', errors='ignore')
            return '\n'.join(text.splitlines()[-lines:])
        except FileNotFoundError:
            return 'No logs yet...'
        except Exception as exc:
            return f'Error reading logs: {exc}'

    def get_logs(self, lines=100):
        '''Get recent log lines as list (compatibility).'''
        text = self.get_recent_logs(lines)
        return text.splitlines()

    def clear_logs(self):
        '''Clear today's log file.'''
        try:
            with self._lock:
                self._roll_if_needed()
                with open(self.log_file, 'w', encoding='utf-8') as handle:
                    handle.write('')
                self.log_buffer = StringIO()
            return True
        except Exception:
            return False

    def clear(self):
        '''Backward-compatible alias.'''
        return self.clear_logs()


# Global dashboard logger instance
dashboard_logger = DashboardLogCapture()
