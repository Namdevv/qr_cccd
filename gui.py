import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import csv
from tkinter import font as tkfont
import threading
import queue
from datetime import datetime
import cv2
from pyzbar.pyzbar import decode
import time
import sys
try:
    import winsound
except Exception:
    winsound = None


class TableGUI:
    def __init__(self):
        self.queue = queue.Queue()
        self.root = tk.Tk()
        self.root.title("Kết quả quét - Bảng")

        # Styling
        s = ttk.Style(self.root)
        s.theme_use('clam')
        header_font = tkfont.nametofont('TkHeadingFont')
        header_font.configure(size=10, weight='bold')

        top = tk.Frame(self.root)
        top.pack(fill='x', padx=6, pady=6)

        self.scan_btn = tk.Button(top, text="Quét QR", command=self.start_scan_thread)
        self.scan_btn.pack(side='left', padx=(0,6))

        self.export_btn = tk.Button(top, text="Xuất CSV", command=self.export_csv)
        self.export_btn.pack(side='left', padx=(0,6))

        self.clear_btn = tk.Button(top, text="Xóa", command=self.clear_rows)
        self.clear_btn.pack(side='left', padx=(0,6))

        self.search_var = tk.StringVar()
        self.search_entry = tk.Entry(top, textvariable=self.search_var)
        self.search_entry.pack(side='right', padx=(6,0))
        self.search_entry.bind('<Return>', lambda e: self.find_next())
        tk.Label(top, text='Tìm:').pack(side='right')

        self.status_label = tk.Label(top, text="Sẵn sàng")
        self.status_label.pack(side='left', padx=6)

        # initial columns: Timestamp + dynamic fields
        self.data_columns = []
        self.tree = ttk.Treeview(self.root, columns=("time",), show='headings', selectmode='none')
        self.tree.heading("time", text="Thời gian")
        self.tree.column("time", width=160, anchor='w', stretch=False)
        self.tree.pack(fill='both', expand=True, side='left')

        # horizontal scrollbar to avoid column truncation when window is small
        hsb = tk.Scrollbar(self.root, orient='horizontal', command=self.tree.xview)
        self.tree.configure(xscrollcommand=hsb.set)
        hsb.pack(side='bottom', fill='x')

        # alternating row colors
        self.tree.tag_configure('odd', background='#ffffff')
        self.tree.tag_configure('even', background='#f3f3f3')

        # Bindings
        self.tree.bind('<Double-1>', self._on_double_click)
        self.tree.bind('<Button-3>', self._on_right_click)
        self.tree.bind('<Button-1>', self._on_single_click)
        self.tree.bind('<Control-c>', lambda e: self._copy_selected_row())


        vsb = ttk.Scrollbar(self.root, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side='right', fill='y')

        self.root.after(200, self._poll_queue)

        # scanning control
        self._scan_thread = None
        self._scan_lock = threading.Lock()
        # selected cell state and overlay
        self.selected_cell = None
        self._cell_overlay = None
        # scan performance config
        self.scan_cfg = {
            'target_w': 640,
            'target_h': 480,
            'skip_frames': 2,
            'use_roi': True,
            'roi_frac': 0.6,  # fraction of shorter side to use as square ROI
        }

    def _poll_queue(self):
        while not self.queue.empty():
            row = self.queue.get()
            # row is dict: { 'timestamp':..., 'fields': {name: value, ...} }
            self._insert_row(row)
        self.root.after(200, self._poll_queue)

    def _ensure_columns(self, field_names):
        # if new fields exceed existing, reconfigure tree columns
        needed = [n for n in field_names if n not in self.data_columns]
        if not needed:
            return
        # append needed to data_columns
        self.data_columns.extend(needed)
        cols = ("time",) + tuple(self.data_columns)
        # preserve existing items
        items = [(self.tree.item(i, 'values')) for i in self.tree.get_children()]
        self.tree.config(columns=cols)
        # configure headings
        self.tree.heading('time', text='Thời gian', command=lambda c='time': self._autosize_column(c))
        self.tree.column('time', width=160, anchor='w', stretch=False)
        for name in self.data_columns:
            # map common English keys to Vietnamese headings
            heading = name
            if name == 'CCCD':
                heading = 'Số CCCD'
            elif name == 'Extra':
                heading = 'Ghi chú'
            elif name == 'FullName':
                heading = 'Họ và tên'
            elif name == 'DOB':
                heading = 'Ngày sinh'
            elif name == 'Gender':
                heading = 'Giới tính'
            elif name == 'Address':
                heading = 'Địa chỉ'
            elif name == 'IssueDate':
                heading = 'Ngày cấp'
            self.tree.heading(name, text=heading, command=(lambda c=name: (lambda: self._autosize_column(c)))())
            self.tree.column(name, width=200, anchor='w', stretch=False)

        # restore items if possible (best-effort) - trim values to new column count
        for i in self.tree.get_children():
            self.tree.delete(i)
        for vals in items:
            if len(vals) > len(cols):
                vals = vals[:len(cols)]
            self.tree.insert("", "end", values=vals)

    def _insert_row(self, row):
        ts = row.get('timestamp')
        fields = row.get('fields', {})
        # ensure columns exist
        self._ensure_columns(list(fields.keys()))
        # build values list matching columns order
        vals = [ts]
        for name in self.data_columns:
            vals.append(fields.get(name, ""))
        idx = len(self.tree.get_children())
        tag = 'even' if idx % 2 == 0 else 'odd'
        self.tree.insert("", "end", values=vals, tags=(tag,))
        self._autosize_columns()
        # expand window to fit content when new wide data added
        self.root.after(80, self._fit_to_content)
        # if no cell selected yet, select the newly added row, first column
        if not self.selected_cell:
            children = self.tree.get_children()
            if children:
                new_iid = children[-1]
                first_col = list(self.tree['columns'])[0]
                self._show_cell_overlay(new_iid, first_col)

    def add_row(self, timestamp, fields: dict, raw: str):
        # raw is kept for compatibility but not used as a column
        self.queue.put({'timestamp': timestamp, 'fields': fields})

    def start_scan_thread(self):
        if self._scan_lock.locked():
            return
        t = threading.Thread(target=self._scan_once, daemon=True)
        t.start()

    def _scan_once(self):
        with self._scan_lock:
            self._set_status('Mở camera...')
            self.root.after(0, lambda: self.scan_btn.config(state='disabled'))
            cap = cv2.VideoCapture(0)
            # try to set capture resolution to target (may be ignored by device)
            try:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.scan_cfg['target_w'])
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.scan_cfg['target_h'])
            except Exception:
                pass
            found = None
            start = time.time()
            frame_idx = 0
            while True:
                ret, frame = cap.read()
                if not ret:
                    break
                frame_idx += 1
                # skip decoding on some frames to reduce CPU
                if self.scan_cfg.get('skip_frames', 1) > 1 and (frame_idx % self.scan_cfg['skip_frames']) != 0:
                    cv2.imshow('Quét QR (nhấn q để hủy)', frame)
                    if cv2.waitKey(1) & 0xFF == ord('q'):
                        break
                    if time.time() - start > 20:
                        break
                    continue

                orig_h, orig_w = frame.shape[:2]
                proc = frame
                # crop ROI centered if enabled
                if self.scan_cfg.get('use_roi', False):
                    frac = max(0.1, min(1.0, float(self.scan_cfg.get('roi_frac', 0.6))))
                    short = min(orig_w, orig_h)
                    roi_size = int(short * frac)
                    cx, cy = orig_w // 2, orig_h // 2
                    x1 = max(0, cx - roi_size // 2)
                    y1 = max(0, cy - roi_size // 2)
                    x2 = min(orig_w, x1 + roi_size)
                    y2 = min(orig_h, y1 + roi_size)
                    proc = frame[y1:y2, x1:x2]
                    cv2.rectangle(frame, (x1, y1), (x2, y2), (255, 200, 0), 2)

                # resize to target to reduce decode cost
                try:
                    proc = cv2.resize(proc, (self.scan_cfg['target_w'], self.scan_cfg['target_h']), interpolation=cv2.INTER_LINEAR)
                except Exception:
                    pass

                # grayscale for faster decode
                try:
                    proc_gray = cv2.cvtColor(proc, cv2.COLOR_BGR2GRAY)
                except Exception:
                    proc_gray = proc

                decoded = decode(proc_gray)
                if decoded:
                    data = decoded[0].data.decode('utf-8')
                    found = data
                    cv2.imshow('Quét QR (nhấn q để hủy)', frame)
                    cv2.waitKey(100)
                    break

                cv2.imshow('Quét QR (nhấn q để hủy)', frame)
                if cv2.waitKey(1) & 0xFF == ord('q'):
                    break
                # optional timeout 20s
                if time.time() - start > 20:
                    break

            cap.release()
            cv2.destroyWindow('Quét QR (nhấn q để hủy)')

            if found:
                self._set_status('Quét thành công')
                self._play_beep()
                timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                fields = self._parse_fields(found)
                self.add_row(timestamp, fields, found)
            else:
                self._set_status('Không tìm thấy mã')

            self.root.after(0, lambda: self.scan_btn.config(state='normal'))
            time.sleep(0.2)
            self._set_status('Sẵn sàng')

    def _parse_fields(self, raw: str) -> dict:
        # Try several parsing strategies to extract named fields or columns
        # 1) key:value per line
        if '\n' in raw and ':' in raw:
            d = {}
            for line in raw.splitlines():
                if ':' in line:
                    k, v = line.split(':', 1)
                    d[k.strip()] = v.strip()
            if d:
                return d

        # 2) Specific CCCD-like pipe-separated format
        # Example: 036203002597|---|Trần Bắc Nam|24122003|Nam|839 Nguyễn...|15012022
        if '|' in raw:
            parts = [p.strip() for p in raw.split('|')]
            # if looks like CCCD (first part numeric and length >=9) and has many parts
            if len(parts) >= 5 and parts[0].replace(' ', '').isdigit():
                # Map to sensible column names
                mapping = {}
                mapping['CCCD'] = parts[0]
                # second field can be placeholder (e.g., '---')
                mapping['Extra'] = parts[1] if len(parts) > 1 else ''
                mapping['FullName'] = parts[2] if len(parts) > 2 else ''
                # DOB in ddmmyyyy -> normalize to dd/mm/yyyy when possible
                dob_raw = parts[3] if len(parts) > 3 else ''
                mapping['DOB'] = self._format_yyyymmdd_like(dob_raw)
                mapping['Gender'] = parts[4] if len(parts) > 4 else ''
                mapping['Address'] = parts[5] if len(parts) > 5 else ''
                mapping['IssueDate'] = self._format_yyyymmdd_like(parts[6]) if len(parts) > 6 else ''
                return mapping

        # 3) comma or semicolon separated
        sep = None
        if ',' in raw:
            sep = ','
        elif ';' in raw:
            sep = ';'
        elif '|' in raw:
            sep = '|'
        if sep:
            parts = [p.strip() for p in raw.split(sep) if p.strip()]
            return {f'Field{i+1}': parts[i] if i < len(parts) else '' for i in range(len(parts))}

        # 4) fallback: single raw column
        return {'Value': raw}

    def _format_yyyymmdd_like(self, s: str) -> str:
        s = (s or '').strip()
        # handle ddmmyyyy or dmyyyy without separators
        if len(s) == 8 and s.isdigit():
            return f"{s[0:2]}/{s[2:4]}/{s[4:8]}"
        # handle ddmmyy
        if len(s) == 6 and s.isdigit():
            return f"{s[0:2]}/{s[2:4]}/{s[4:6]}"
        return s

    def _play_beep(self):
        try:
            if winsound:
                winsound.MessageBeep(winsound.MB_OK)
            else:
                print('\a')
        except Exception:
            try:
                print('\a')
            except Exception:
                pass

    def _set_status(self, text):
        try:
            self.root.after(0, lambda: self.status_label.config(text=text))
        except Exception:
            pass

    def _autosize_columns(self):
        # Adjust each column width based on content (simple heuristic)
        for col in self.tree['columns']:
            max_w = tkfont.Font().measure(self.tree.heading(col)['text']) + 20
            for item in self.tree.get_children():
                v = self.tree.set(item, col)
                w = tkfont.Font().measure(str(v)) + 20
                if w > max_w:
                    max_w = w
            try:
                self.tree.column(col, width=max_w)
            except Exception:
                pass

    def _autosize_column(self, col):
        max_w = tkfont.Font().measure(self.tree.heading(col)['text']) + 20
        for item in self.tree.get_children():
            v = self.tree.set(item, col)
            w = tkfont.Font().measure(str(v)) + 20
            if w > max_w:
                max_w = w
        try:
            self.tree.column(col, width=max_w)
        except Exception:
            pass

    def export_csv(self):
        path = filedialog.asksaveasfilename(defaultextension='.csv', filetypes=[('CSV', '*.csv')])
        if not path:
            return
        cols = list(self.tree['columns'])
        try:
            with open(path, 'w', newline='', encoding='utf-8') as f:
                w = csv.writer(f)
                # write Vietnamese headings
                headers = [self.tree.heading(c)['text'] for c in cols]
                w.writerow(headers)
                for iid in self.tree.get_children():
                    row = [self.tree.set(iid, c) for c in cols]
                    w.writerow(row)
            messagebox.showinfo('Xuất CSV', f'Đã xuất {len(self.tree.get_children())} hàng tới {path}')
        except Exception as e:
            messagebox.showerror('Lỗi', str(e))

    def clear_rows(self):
        if not self.tree.get_children():
            return
        if not messagebox.askyesno('Xóa', 'Xóa toàn bộ dữ liệu?'):
            return
        for i in list(self.tree.get_children()):
            self.tree.delete(i)

    def find_next(self):
        term = self.search_var.get().strip().lower()
        if not term:
            return
        for iid in self.tree.get_children():
            vals = ' '.join([str(self.tree.set(iid, c)) for c in self.tree['columns']]).lower()
            if term in vals:
                # show overlay on first data column for this row
                cols = list(self.tree['columns'])
                target_col = cols[1] if len(cols) > 1 else cols[0]
                self._show_cell_overlay(iid, target_col)
                self.tree.see(iid)
                return
        messagebox.showinfo('Tìm', 'Không tìm thấy')

    def _on_double_click(self, event):
        iid = self.tree.identify_row(event.y)
        col_id = self.tree.identify_column(event.x)
        if not iid:
            return
        # show details for whole row
        cols = list(self.tree['columns'])
        data = '\n'.join([f"{self.tree.heading(c)['text']}: {self.tree.set(iid,c)}" for c in cols])
        messagebox.showinfo('Chi tiết hàng', data)

    def _on_right_click(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        # determine column under cursor
        col_id = self.tree.identify_column(event.x)
        cell_text = None
        try:
            if col_id and col_id.startswith('#'):
                idx = int(col_id.lstrip('#')) - 1
                cols = list(self.tree['columns'])
                if 0 <= idx < len(cols):
                    col_key = cols[idx]
                    cell_text = self.tree.set(iid, col_key)
        except Exception:
            cell_text = None

        menu = tk.Menu(self.root, tearoff=0)
        if cell_text is not None:
            menu.add_command(label='Sao chép ô', command=lambda: self._copy_to_clipboard(cell_text))
        menu.add_command(label='Sao chép hàng', command=lambda: self._copy_to_clipboard('\n'.join([f"{self.tree.heading(c)['text']}: {self.tree.set(iid,c)}" for c in self.tree['columns']])))
        menu.add_command(label='Xóa hàng', command=lambda: self.tree.delete(iid))
        menu.tk_popup(event.x_root, event.y_root)

    def _copy_to_clipboard(self, text):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
        except Exception:
            pass

    def _copy_selected_row(self):
        # if a cell is selected, copy that cell
        if self.selected_cell:
            iid, col = self.selected_cell
            try:
                val = self.tree.set(iid, col)
                self._copy_to_clipboard(val)
                return
            except Exception:
                pass
        # fallback: copy first selected row (if any)
        sel = self.tree.selection()
        if sel:
            iid = sel[0]
            text = '\n'.join([f"{self.tree.heading(c)['text']}: {self.tree.set(iid,c)}" for c in self.tree['columns']])
            self._copy_to_clipboard(text)

    def _on_single_click(self, event):
        iid = self.tree.identify_row(event.y)
        col_id = self.tree.identify_column(event.x)
        if not iid or not col_id:
            return
        try:
            idx = int(col_id.lstrip('#')) - 1
            cols = list(self.tree['columns'])
            if 0 <= idx < len(cols):
                col_key = cols[idx]
                self.selected_cell = (iid, col_key)
                self._show_cell_overlay(iid, col_key)
        except Exception:
            return

    def _show_cell_overlay(self, iid, col_key):
        # remove old overlay
        try:
            if self._cell_overlay:
                self._cell_overlay.destroy()
                self._cell_overlay = None
        except Exception:
            pass
        try:
            bbox = self.tree.bbox(iid, col_key)
            if not bbox:
                return
            x, y, w, h = bbox
            val = self.tree.set(iid, col_key)
            lbl = tk.Label(self.tree, text=val, bg='#fffd99', anchor='w')
            lbl.place(x=x, y=y, width=w, height=h)
            self._cell_overlay = lbl
        except Exception:
            pass

    def _fit_to_content(self):
        # autosize all columns then expand window width if needed
        self._autosize_columns()
        total = 0
        for c in self.tree['columns']:
            try:
                w = int(self.tree.column(c, option='width'))
            except Exception:
                w = 100
            total += w
        # add padding for treeview border and scrollbar
        total += 80
        try:
            cur_w = self.root.winfo_width()
            if total > cur_w:
                cur_h = self.root.winfo_height()
                # set new geometry while keeping height
                self.root.geometry(f"{total}x{cur_h}")
        except Exception:
            pass


def start_gui():
    gui = TableGUI()
    return gui

