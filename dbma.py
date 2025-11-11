

import os
import sqlite3
import csv
from datetime import datetime, date
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog
from decimal import Decimal, ROUND_HALF_UP

DB_FILE = 'restaurant.db'
INVOICE_DIR = 'invoices'

# ---------- Utility functions ----------

def moneyfmt(value):
    """Format a numeric value to 2 decimal places as string."""
    try:
        d = Decimal(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        return f"{d:.2f}"
    except Exception:
        return "0.00"


# ---------- Database layer ----------
class Database:
    def __init__(self, db_path=DB_FILE):
        self.db_path = db_path
        self.conn = sqlite3.connect(self.db_path, detect_types=sqlite3.PARSE_DECLTYPES|sqlite3.PARSE_COLNAMES)
        self.conn.row_factory = sqlite3.Row
        self._create_schema()

    def _create_schema(self):
        c = self.conn.cursor()
        # Menu items
        c.execute('''
        CREATE TABLE IF NOT EXISTS MenuItems (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            category TEXT,
            price REAL NOT NULL CHECK(price>=0),
            active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        ''')
        # Tables (for dine-in)
        c.execute('''
        CREATE TABLE IF NOT EXISTS Tables (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            seats INTEGER DEFAULT 4,
            active INTEGER DEFAULT 1
        )
        ''')
        # Orders
        c.execute('''
        CREATE TABLE IF NOT EXISTS Orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            table_id INTEGER,
            status TEXT NOT NULL DEFAULT 'OPEN', -- OPEN, PAID, CANCELLED
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP,
            total REAL DEFAULT 0,
            FOREIGN KEY(table_id) REFERENCES Tables(id)
        )
        ''')
        # Order items
        c.execute('''
        CREATE TABLE IF NOT EXISTS OrderItems (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            menu_item_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            price REAL NOT NULL,
            qty INTEGER NOT NULL DEFAULT 1 CHECK(qty>0),
            subtotal REAL NOT NULL,
            FOREIGN KEY(order_id) REFERENCES Orders(id),
            FOREIGN KEY(menu_item_id) REFERENCES MenuItems(id)
        )
        ''')
        # Payments / receipts
        c.execute('''
        CREATE TABLE IF NOT EXISTS Payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            method TEXT,
            paid_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(order_id) REFERENCES Orders(id)
        )
        ''')
        self.conn.commit()
        # Ensure some default tables exist
        c.execute('SELECT COUNT(*) FROM Tables')
        if c.fetchone()[0] == 0:
            default_tables = [('T1',4),('T2',4),('T3',6),('T4',2)]
            c.executemany('INSERT INTO Tables(name,seats) VALUES(?,?)', default_tables)
            self.conn.commit()

    # Menu operations
    def add_menu_item(self, name, category, price):
        try:
            with self.conn:
                self.conn.execute('INSERT INTO MenuItems(name,category,price) VALUES(?,?,?)', (name,category,price))
            return True, None
        except sqlite3.IntegrityError as e:
            return False, str(e)

    def update_menu_item(self, item_id, name, category, price, active):
        with self.conn:
            self.conn.execute('UPDATE MenuItems SET name=?, category=?, price=?, active=? WHERE id=?', (name,category,price,1 if active else 0,item_id))

    def delete_menu_item(self, item_id):
        with self.conn:
            # soft delete by setting active=0
            self.conn.execute('UPDATE MenuItems SET active=0 WHERE id=?', (item_id,))

    def list_menu_items(self, only_active=True):
        c = self.conn.cursor()
        if only_active:
            c.execute('SELECT * FROM MenuItems WHERE active=1 ORDER BY category,name')
        else:
            c.execute('SELECT * FROM MenuItems ORDER BY category,name')
        return c.fetchall()

    # Table ops
    def list_tables(self):
        c = self.conn.cursor()
        c.execute('SELECT * FROM Tables ORDER BY name')
        return c.fetchall()

    # Order operations
    def create_order(self, table_id=None):
        with self.conn:
            cur = self.conn.execute('INSERT INTO Orders(table_id,status,created_at) VALUES(?,"OPEN",CURRENT_TIMESTAMP)', (table_id,))
            return cur.lastrowid

    def add_order_item(self, order_id, menu_item_id, qty=1):
        # read menu item
        c = self.conn.cursor()
        c.execute('SELECT id,name,price,active FROM MenuItems WHERE id=?', (menu_item_id,))
        mi = c.fetchone()
        if not mi:
            raise ValueError('Menu item not found')
        if mi['active']==0:
            raise ValueError('Menu item is inactive')
        price = float(mi['price'])
        subtotal = price * int(qty)
        with self.conn:
            self.conn.execute('INSERT INTO OrderItems(order_id,menu_item_id,name,price,qty,subtotal) VALUES(?,?,?,?,?,?)', (order_id, menu_item_id, mi['name'], price, qty, subtotal))
            self._recalculate_order(order_id)

    def update_order_item_qty(self, order_item_id, qty):
        c = self.conn.cursor()
        c.execute('SELECT price FROM OrderItems WHERE id=?', (order_item_id,))
        row = c.fetchone()
        if not row:
            raise ValueError('Order item not found')
        price = float(row['price'])
        subtotal = price * int(qty)
        with self.conn:
            self.conn.execute('UPDATE OrderItems SET qty=?, subtotal=? WHERE id=?', (qty, subtotal, order_item_id))
            # find order id
            c.execute('SELECT order_id FROM OrderItems WHERE id=?', (order_item_id,))
            order_id = c.fetchone()['order_id']
            self._recalculate_order(order_id)

    def remove_order_item(self, order_item_id):
        c = self.conn.cursor()
        c.execute('SELECT order_id FROM OrderItems WHERE id=?', (order_item_id,))
        row = c.fetchone()
        if not row:
            return
        order_id = row['order_id']
        with self.conn:
            self.conn.execute('DELETE FROM OrderItems WHERE id=?', (order_item_id,))
            self._recalculate_order(order_id)

    def list_order_items(self, order_id):
        c = self.conn.cursor()
        c.execute('SELECT * FROM OrderItems WHERE order_id=?', (order_id,))
        return c.fetchall()

    def get_order(self, order_id):
        c = self.conn.cursor()
        c.execute('SELECT * FROM Orders WHERE id=?', (order_id,))
        return c.fetchone()

    def _recalculate_order(self, order_id):
        c = self.conn.cursor()
        c.execute('SELECT SUM(subtotal) as s FROM OrderItems WHERE order_id=?', (order_id,))
        s = c.fetchone()['s']
        total = float(s) if s else 0.0
        with self.conn:
            self.conn.execute('UPDATE Orders SET total=?, updated_at=CURRENT_TIMESTAMP WHERE id=?', (total, order_id))

    def list_open_orders(self):
        c = self.conn.cursor()
        c.execute("SELECT o.*, t.name as table_name FROM Orders o LEFT JOIN Tables t ON o.table_id=t.id WHERE o.status='OPEN' ORDER BY o.created_at DESC")
        return c.fetchall()

    def close_order(self, order_id, amount_paid, method='CASH'):
        # transaction: add payment, set order status to PAID
        with self.conn:
            self.conn.execute('INSERT INTO Payments(order_id,amount,method,paid_at) VALUES(?,?,?,CURRENT_TIMESTAMP)', (order_id, amount_paid, method))
            self.conn.execute("UPDATE Orders SET status='PAID', updated_at=CURRENT_TIMESTAMP WHERE id=?", (order_id,))

    def get_payments_for_order(self, order_id):
        c = self.conn.cursor()
        c.execute('SELECT * FROM Payments WHERE order_id=?', (order_id,))
        return c.fetchall()

    # Reports
    def report_sales_by_date(self, day=None):
        # day: datetime.date
        c = self.conn.cursor()
        if day is None:
            day = date.today()
        start = datetime.combine(day, datetime.min.time())
        end = datetime.combine(day, datetime.max.time())
        c.execute('''SELECT o.id, o.created_at, o.total, p.amount, t.name as table_name
                     FROM Orders o LEFT JOIN Payments p ON o.id=p.order_id LEFT JOIN Tables t ON o.table_id=t.id
                     WHERE o.status='PAID' AND o.created_at BETWEEN ? AND ? ORDER BY o.created_at''', (start, end))
        return c.fetchall()

    def report_popular_items(self, limit=10):
        c = self.conn.cursor()
        c.execute('''SELECT oi.name, SUM(oi.qty) as total_qty, SUM(oi.subtotal) as total_amount
                     FROM OrderItems oi JOIN Orders o ON oi.order_id=o.id
                     WHERE o.status='PAID'
                     GROUP BY oi.menu_item_id ORDER BY total_qty DESC LIMIT ?''', (limit,))
        return c.fetchall()

    # Utilities
    def backup_db(self, backup_path):
        self.conn.commit()
        self.conn.close()
        import shutil
        shutil.copy(self.db_path, backup_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row


# ---------- GUI / Application layer ----------
class RestaurantApp:
    def __init__(self, root):
        self.root = root
        self.root.title('Restaurant Order Management System')
        self.db = Database()
        self._build_ui()
        # ensure invoice dir
        os.makedirs(INVOICE_DIR, exist_ok=True)

    def _build_ui(self):
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill='both', expand=True)

        self.menu_frame = ttk.Frame(self.notebook)
        self.orders_frame = ttk.Frame(self.notebook)
        self.billing_frame = ttk.Frame(self.notebook)
        self.reports_frame = ttk.Frame(self.notebook)

        self.notebook.add(self.menu_frame, text='Menu Management')
        self.notebook.add(self.orders_frame, text='Tables & Orders')
        self.notebook.add(self.billing_frame, text='Billing')
        self.notebook.add(self.reports_frame, text='Reports')

        self._build_menu_tab()
        self._build_orders_tab()
        self._build_billing_tab()
        self._build_reports_tab()

    # ---------------- Menu Tab ----------------
    def _build_menu_tab(self):
        top = ttk.Frame(self.menu_frame)
        top.pack(fill='x', padx=8, pady=6)
        ttk.Label(top, text='Search:').pack(side='left')
        self.menu_search_var = tk.StringVar()
        e = ttk.Entry(top, textvariable=self.menu_search_var)
        e.pack(side='left', padx=4)
        ttk.Button(top, text='Go', command=self.refresh_menu_list).pack(side='left')
        ttk.Button(top, text='Add Item', command=self.add_menu_item_dialog).pack(side='right')
        ttk.Button(top, text='Import Sample Items', command=self.import_sample_items).pack(side='right', padx=4)

        cols = ('id','name','category','price','active')
        self.menu_tree = ttk.Treeview(self.menu_frame, columns=cols, show='headings', selectmode='browse')
        for col in cols:
            self.menu_tree.heading(col, text=col.title())
        self.menu_tree.column('id', width=40)
        self.menu_tree.column('price', width=80)
        self.menu_tree.pack(fill='both', expand=True, padx=8, pady=8)
        self.menu_tree.bind('<Double-1>', self.on_menu_item_double)

        bottom = ttk.Frame(self.menu_frame)
        bottom.pack(fill='x', padx=8, pady=6)
        ttk.Button(bottom, text='Edit Selected', command=self.edit_selected_menu).pack(side='left')
        ttk.Button(bottom, text='Deactivate Selected', command=self.deactivate_selected_menu).pack(side='left', padx=4)

        self.refresh_menu_list()

    def refresh_menu_list(self):
        q = self.menu_search_var.get().strip().lower()
        rows = self.db.list_menu_items(only_active=False)
        for i in self.menu_tree.get_children():
            self.menu_tree.delete(i)
        for r in rows:
            if q and q not in r['name'].lower() and (not r['category'] or q not in r['category'].lower()):
                continue
            self.menu_tree.insert('', 'end', values=(r['id'], r['name'], r['category'] or '', moneyfmt(r['price']), 'Yes' if r['active'] else 'No'))

    def add_menu_item_dialog(self):
        dlg = MenuItemDialog(self.root, title='Add Menu Item')
        if dlg.result:
            name, category, price = dlg.result
            ok, err = self.db.add_menu_item(name, category, float(price))
            if not ok:
                messagebox.showerror('Error', f'Could not add item: {err}')
            self.refresh_menu_list()

    def edit_selected_menu(self):
        sel = self.menu_tree.selection()
        if not sel:
            messagebox.showinfo('Select', 'Select a menu item first')
            return
        vals = self.menu_tree.item(sel[0])['values']
        item_id = vals[0]
        # fetch item
        items = [r for r in self.db.list_menu_items(only_active=False) if r['id']==item_id]
        if not items:
            messagebox.showerror('Error','Item not found')
            return
        r = items[0]
        dlg = MenuItemDialog(self.root, title='Edit Menu Item', name=r['name'], category=r['category'], price=moneyfmt(r['price']), active=bool(r['active']))
        if dlg.result:
            name, category, price = dlg.result
            self.db.update_menu_item(item_id, name, category, float(price), dlg.active_var.get())
            self.refresh_menu_list()

    def deactivate_selected_menu(self):
        sel = self.menu_tree.selection()
        if not sel:
            messagebox.showinfo('Select','Select a menu item first')
            return
        vals = self.menu_tree.item(sel[0])['values']
        item_id = vals[0]
        if messagebox.askyesno('Confirm','Deactivate selected menu item?'):
            self.db.delete_menu_item(item_id)
            self.refresh_menu_list()

    def on_menu_item_double(self, event):
        self.edit_selected_menu()

    def import_sample_items(self):
        sample = [
            ('Margherita Pizza','Main',199.0),
            ('Veg Burger','Main',129.0),
            ('French Fries','Sides',79.0),
            ('Pepsi','Beverage',39.0),
            ('Garlic Bread','Sides',99.0),
            ('Paneer Butter Masala','Main',249.0),
            ('Gulab Jamun','Dessert',59.0)
        ]
        added = 0
        for name,cat,price in sample:
            ok,err = self.db.add_menu_item(name,cat,price)
            if ok:
                added += 1
        messagebox.showinfo('Import', f'Imported {added} items (duplicates skipped)')
        self.refresh_menu_list()

    # ---------------- Orders Tab ----------------
    def _build_orders_tab(self):
        left = ttk.Frame(self.orders_frame)
        left.pack(side='left', fill='y', padx=8, pady=8)
        right = ttk.Frame(self.orders_frame)
        right.pack(side='left', fill='both', expand=True, padx=8, pady=8)

        ttk.Label(left, text='Tables').pack()
        self.tables_listbox = tk.Listbox(left, height=12)
        self.tables_listbox.pack(fill='y')
        self.tables_listbox.bind('<<ListboxSelect>>', self.on_table_select)
        ttk.Button(left, text='New Order', command=self.create_order_for_selected_table).pack(fill='x', pady=4)
        ttk.Button(left, text='Open Orders', command=self.refresh_open_orders).pack(fill='x')

        # orders tree
        cols = ('order_id','table','status','created','total')
        self.orders_tree = ttk.Treeview(left, columns=cols, show='headings', selectmode='browse', height=8)
        for c in cols:
            self.orders_tree.heading(c, text=c.title())
        self.orders_tree.pack(fill='both', pady=8)
        self.orders_tree.bind('<<TreeviewSelect>>', self.on_order_select)

        # right: order items and menu
        ttk.Label(right, text='Order Items').pack()
        cols2 = ('oi_id','name','price','qty','subtotal')
        self.orderitems_tree = ttk.Treeview(right, columns=cols2, show='headings', height=10)
        for c in cols2:
            self.orderitems_tree.heading(c, text=c.title())
        self.orderitems_tree.pack(fill='both', expand=True)

        bottom = ttk.Frame(right)
        bottom.pack(fill='x', pady=6)
        ttk.Button(bottom, text='Add From Menu', command=self.add_from_menu_to_selected_order).pack(side='left')
        ttk.Button(bottom, text='Edit Qty', command=self.edit_selected_order_item_qty).pack(side='left', padx=4)
        ttk.Button(bottom, text='Remove Item', command=self.remove_selected_order_item).pack(side='left')
        ttk.Button(bottom, text='Transfer Table', command=self.transfer_table_of_selected_order).pack(side='right')

        self.refresh_tables()
        self.refresh_open_orders()

    def refresh_tables(self):
        self.tables_listbox.delete(0, 'end')
        tables = self.db.list_tables()
        for t in tables:
            self.tables_listbox.insert('end', f"{t['id']}: {t['name']} (seats:{t['seats']})")

    def on_table_select(self, event):
        pass

    def create_order_for_selected_table(self):
        sel = self.tables_listbox.curselection()
        if not sel:
            messagebox.showinfo('Select','Select a table first')
            return
        line = self.tables_listbox.get(sel[0])
        table_id = int(line.split(':',1)[0])
        oid = self.db.create_order(table_id)
        messagebox.showinfo('Order Created', f'Order {oid} created for table {table_id}')
        self.refresh_open_orders()

    def refresh_open_orders(self):
        for i in self.orders_tree.get_children():
            self.orders_tree.delete(i)
        rows = self.db.list_open_orders()
        for r in rows:
            self.orders_tree.insert('', 'end', values=(r['id'], r['table_name'] or 'N/A', r['status'], r['created_at'], moneyfmt(r['total'])))

    def on_order_select(self, event):
        sel = self.orders_tree.selection()
        if not sel:
            return
        oid = self.orders_tree.item(sel[0])['values'][0]
        self.current_order_id = oid
        self.refresh_order_items(oid)

    def refresh_order_items(self, order_id):
        for i in self.orderitems_tree.get_children():
            self.orderitems_tree.delete(i)
        items = self.db.list_order_items(order_id)
        for it in items:
            self.orderitems_tree.insert('', 'end', values=(it['id'], it['name'], moneyfmt(it['price']), it['qty'], moneyfmt(it['subtotal'])))

    def add_from_menu_to_selected_order(self):
        sel = getattr(self, 'current_order_id', None)
        if not sel:
            messagebox.showinfo('Select','Select an order first')
            return
        # show menu selection dialog
        dlg = MenuSelectDialog(self.root, self.db)
        if dlg.result:
            menu_id, qty = dlg.result
            try:
                self.db.add_order_item(sel, menu_id, qty)
                self.refresh_order_items(sel)
                self.refresh_open_orders()
            except Exception as e:
                messagebox.showerror('Error', str(e))

    def edit_selected_order_item_qty(self):
        sel = self.orderitems_tree.selection()
        if not sel:
            messagebox.showinfo('Select','Select an order item')
            return
        vals = self.orderitems_tree.item(sel[0])['values']
        oi_id = vals[0]
        cur_qty = vals[3]
        ans = simpledialog.askinteger('Qty', 'Enter new quantity', initialvalue=cur_qty, minvalue=1)
        if ans:
            self.db.update_order_item_qty(oi_id, ans)
            self.refresh_order_items(self.current_order_id)
            self.refresh_open_orders()

    def remove_selected_order_item(self):
        sel = self.orderitems_tree.selection()
        if not sel:
            messagebox.showinfo('Select','Select an order item')
            return
        vals = self.orderitems_tree.item(sel[0])['values']
        oi_id = vals[0]
        if messagebox.askyesno('Confirm','Remove this item?'):
            self.db.remove_order_item(oi_id)
            self.refresh_order_items(self.current_order_id)
            self.refresh_open_orders()

    def transfer_table_of_selected_order(self):
        sel = self.orders_tree.selection()
        if not sel:
            messagebox.showinfo('Select','Select an order')
            return
        oid = self.orders_tree.item(sel[0])['values'][0]
        tables = self.db.list_tables()
        choices = {str(t['id']): t for t in tables}
        choice = simpledialog.askstring('Transfer', 'Enter target table id:')
        if choice and choice in choices:
            with self.db.conn:
                self.db.conn.execute('UPDATE Orders SET table_id=? WHERE id=?', (int(choice), oid))
            messagebox.showinfo('OK','Table transferred')
            self.refresh_open_orders()
        else:
            messagebox.showinfo('Cancelled','Invalid table id')

    # ---------------- Billing Tab ----------------
    def _build_billing_tab(self):
        top = ttk.Frame(self.billing_frame)
        top.pack(fill='x', padx=8, pady=6)
        ttk.Label(top, text='Select Open Order').pack(side='left')
        self.bill_order_combo = ttk.Combobox(top, state='readonly')
        self.bill_order_combo.pack(side='left', padx=4)
        ttk.Button(top, text='Load', command=self.load_order_for_billing).pack(side='left')
        ttk.Button(top, text='Refresh', command=self.refresh_bill_orders).pack(side='left', padx=4)

        self.bill_items_tree = ttk.Treeview(self.billing_frame, columns=('name','price','qty','subtotal'), show='headings')
        for c in ('name','price','qty','subtotal'):
            self.bill_items_tree.heading(c, text=c.title())
        self.bill_items_tree.pack(fill='both', expand=True, padx=8, pady=8)

        bottom = ttk.Frame(self.billing_frame)
        bottom.pack(fill='x', padx=8, pady=6)
        ttk.Label(bottom, text='Subtotal:').pack(side='left')
        self.subtotal_var = tk.StringVar(value='0.00')
        ttk.Label(bottom, textvariable=self.subtotal_var).pack(side='left', padx=4)
        ttk.Button(bottom, text='Apply Payment', command=self.apply_payment).pack(side='right')
        ttk.Button(bottom, text='Save Invoice', command=self.save_invoice).pack(side='right', padx=4)

        self.refresh_bill_orders()

    def refresh_bill_orders(self):
        rows = self.db.list_open_orders()
        items = [f"{r['id']} - {r['table_name'] or 'N/A'} - {moneyfmt(r['total'])}" for r in rows]
        self.bill_order_combo['values'] = items

    def load_order_for_billing(self):
        v = self.bill_order_combo.get()
        if not v:
            messagebox.showinfo('Select','Select an open order')
            return
        order_id = int(v.split('-',1)[0].strip())
        self.current_billing_order = order_id
        items = self.db.list_order_items(order_id)
        for i in self.bill_items_tree.get_children():
            self.bill_items_tree.delete(i)
        subtotal = 0
        for it in items:
            self.bill_items_tree.insert('', 'end', values=(it['name'], moneyfmt(it['price']), it['qty'], moneyfmt(it['subtotal'])))
            subtotal += float(it['subtotal'])
        self.subtotal_var.set(moneyfmt(subtotal))

    def apply_payment(self):
        if not hasattr(self,'current_billing_order'):
            messagebox.showinfo('Select','Load order first')
            return
        order = self.db.get_order(self.current_billing_order)
        if not order:
            messagebox.showerror('Error','Order missing')
            return
        total = float(order['total'])
        if total<=0:
            messagebox.showinfo('Zero','Order total is zero')
            return
        amt = simpledialog.askfloat('Payment','Enter amount received', minvalue=0.0, initialvalue=total)
        if amt is None:
            return
        method = simpledialog.askstring('Method','Enter payment method (CASH/CARD/UPI)', initialvalue='CASH')
        try:
            self.db.close_order(self.current_billing_order, amt, method or 'CASH')
            messagebox.showinfo('Paid', f'Order {self.current_billing_order} marked as PAID')
            self.refresh_open_orders(); self.refresh_bill_orders()
        except Exception as e:
            messagebox.showerror('Error', str(e))

    def save_invoice(self):
        if not hasattr(self,'current_billing_order'):
            messagebox.showinfo('Select','Load order first')
            return
        order = self.db.get_order(self.current_billing_order)
        items = self.db.list_order_items(self.current_billing_order)
        payments = self.db.get_payments_for_order(self.current_billing_order)
        invoice_text = []
        invoice_text.append('INVOICE')
        invoice_text.append(f'Invoice#: {self.current_billing_order}')
        invoice_text.append(f'Date: {datetime.now().isoformat()}')
        invoice_text.append('-'*40)
        for it in items:
            invoice_text.append(f"{it['name']} x{it['qty']} @ {moneyfmt(it['price'])} = {moneyfmt(it['subtotal'])}")
        invoice_text.append('-'*40)
        invoice_text.append(f"Total: {moneyfmt(order['total'])}")
        if payments:
            invoice_text.append('Payments:')
            for p in payments:
                invoice_text.append(f"{p['method']} {moneyfmt(p['amount'])} at {p['paid_at']}")
        fname = os.path.join(INVOICE_DIR, f"invoice_{self.current_billing_order}_{int(datetime.now().timestamp())}.txt")
        with open(fname,'w',encoding='utf-8') as f:
            f.write('\n'.join(invoice_text))
        messagebox.showinfo('Saved', f'Invoice saved as {fname}')

    # ---------------- Reports Tab ----------------
    def _build_reports_tab(self):
        top = ttk.Frame(self.reports_frame)
        top.pack(fill='x', padx=8, pady=6)
        ttk.Label(top, text='Report Date (YYYY-MM-DD)').pack(side='left')
        self.report_date_var = tk.StringVar(value=date.today().isoformat())
        ttk.Entry(top, textvariable=self.report_date_var, width=12).pack(side='left', padx=4)
        ttk.Button(top, text='Daily Sales', command=self.show_daily_sales).pack(side='left', padx=4)
        ttk.Button(top, text='Popular Items', command=self.show_popular_items).pack(side='left', padx=4)
        ttk.Button(top, text='Export Sales CSV', command=self.export_sales_csv).pack(side='right')

        self.report_text = tk.Text(self.reports_frame, height=20)
        self.report_text.pack(fill='both', expand=True, padx=8, pady=6)

    def show_daily_sales(self):
        s = self.report_date_var.get().strip()
        try:
            d = datetime.strptime(s, '%Y-%m-%d').date()
        except Exception:
            messagebox.showerror('Error','Invalid date format')
            return
        rows = self.db.report_sales_by_date(d)
        self.report_text.delete('1.0','end')
        self.report_text.insert('end', f'Daily Sales for {d.isoformat()}\n')
        self.report_text.insert('end', '-'*60 + '\n')
        total = 0
        for r in rows:
            self.report_text.insert('end', f"Order {r['id']} Table {r['table_name']} {moneyfmt(r['total'])} at {r['created_at']}\n")
            total += float(r['total'])
        self.report_text.insert('end', '-'*60 + '\n')
        self.report_text.insert('end', f'Total Sales: {moneyfmt(total)}\n')

    def show_popular_items(self):
        rows = self.db.report_popular_items()
        self.report_text.delete('1.0','end')
        self.report_text.insert('end', 'Popular Items\n')
        self.report_text.insert('end', '-'*60 + '\n')
        for r in rows:
            self.report_text.insert('end', f"{r['name']}: qty {r['total_qty']} amount {moneyfmt(r['total_amount'])}\n")

    def export_sales_csv(self):
        s = self.report_date_var.get().strip()
        try:
            d = datetime.strptime(s, '%Y-%m-%d').date()
        except Exception:
            messagebox.showerror('Error','Invalid date format')
            return
        rows = self.db.report_sales_by_date(d)
        if not rows:
            messagebox.showinfo('No Data','No sales for that date')
            return
        fname = filedialog.asksaveasfilename(defaultextension='.csv', filetypes=[('CSV','*.csv')], initialfile=f'sales_{d.isoformat()}.csv')
        if not fname:
            return
        with open(fname,'w',newline='',encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(['order_id','table','created_at','total'])
            for r in rows:
                writer.writerow([r['id'], r['table_name'], r['created_at'], moneyfmt(r['total'])])
        messagebox.showinfo('Exported', f'CSV exported to {fname}')


# ---------- Dialogs ----------
class MenuItemDialog(simpledialog.Dialog):
    def __init__(self, parent, title=None, name='', category='', price='0.00', active=True):
        self.initial = dict(name=name, category=category, price=price, active=active)
        super().__init__(parent, title)

    def body(self, master):
        ttk.Label(master, text='Name').grid(row=0, column=0)
        self.name_var = tk.StringVar(value=self.initial['name'])
        ttk.Entry(master, textvariable=self.name_var).grid(row=0, column=1)
        ttk.Label(master, text='Category').grid(row=1, column=0)
        self.cat_var = tk.StringVar(value=self.initial['category'])
        ttk.Entry(master, textvariable=self.cat_var).grid(row=1, column=1)
        ttk.Label(master, text='Price').grid(row=2, column=0)
        self.price_var = tk.StringVar(value=self.initial['price'])
        ttk.Entry(master, textvariable=self.price_var).grid(row=2, column=1)
        self.active_var = tk.BooleanVar(value=self.initial['active'])
        ttk.Checkbutton(master, text='Active', variable=self.active_var).grid(row=3, column=0, columnspan=2)
        return None

    def validate(self):
        n = self.name_var.get().strip()
        if not n:
            messagebox.showerror('Validation','Name required')
            return False
        p = self.price_var.get().strip()
        try:
            val = float(p)
            if val < 0:
                raise ValueError()
        except Exception:
            messagebox.showerror('Validation','Invalid price')
            return False
        return True

    def apply(self):
        self.result = (self.name_var.get().strip(), self.cat_var.get().strip(), float(self.price_var.get().strip()))


class MenuSelectDialog(simpledialog.Dialog):
    def __init__(self, parent, db: Database, title='Select Menu Item'):
        self.db = db
        super().__init__(parent, title)

    def body(self, master):
        ttk.Label(master, text='Menu Items').grid(row=0, column=0, columnspan=2)
        self.tree = ttk.Treeview(master, columns=('id','name','price'), show='headings', height=8)
        for c in ('id','name','price'):
            self.tree.heading(c, text=c.title())
        self.tree.grid(row=1, column=0, columnspan=2)
        items = self.db.list_menu_items(only_active=True)
        for it in items:
            self.tree.insert('', 'end', values=(it['id'], it['name'], moneyfmt(it['price'])))
        ttk.Label(master, text='Qty').grid(row=2, column=0)
        self.qty_var = tk.IntVar(value=1)
        ttk.Entry(master, textvariable=self.qty_var, width=6).grid(row=2, column=1)
        return None

    def validate(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showerror('Select','Pick a menu item')
            return False
        try:
            q = int(self.qty_var.get())
            if q<=0:
                raise ValueError()
        except Exception:
            messagebox.showerror('Validation','Invalid qty')
            return False
        return True

    def apply(self):
        sel = self.tree.selection()[0]
        vals = self.tree.item(sel)['values']
        self.result = (vals[0], int(self.qty_var.get()))


# ---------- Main ----------

def main():
    root = tk.Tk()
    style = ttk.Style(root)
    try:
        style.theme_use('clam')
    except Exception:
        pass
    app = RestaurantApp(root)
    root.geometry('1000x700')
    root.mainloop()

if __name__ == '__main__':
    main()
