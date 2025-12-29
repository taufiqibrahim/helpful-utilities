import csv
import json
import locale
import logging
import os
import tabula
import pandas as pd
import numpy as np
from datetime import datetime, timedelta


def generate_monthly_filenames(start_date, end_date, prefix="prefix", separator="_"):
    # Parse string dates to datetime objects
    start = datetime.strptime(start_date, "%Y-%m-%d")
    end = datetime.strptime(end_date, "%Y-%m-%d")

    filenames = []

    # Start from the first month
    current = datetime(start.year, start.month, 1)

    while current <= end:
        month_str = current.strftime("%b").upper()   # 'JAN', 'FEB', etc.
        year_str = current.strftime("%Y")            # '2019', etc.
        filename = f"{prefix}{separator}{month_str}{separator}{year_str}.pdf"
        filenames.append(filename)

        # Move to the first day of the next month
        if current.month == 12:
            current = datetime(current.year + 1, 1, 1)
        else:
            current = datetime(current.year, current.month + 1, 1)

    return filenames


pd.set_option('display.max_rows', 500)

# Set locale to Indonesian
# locale.setlocale(locale.LC_TIME, 'id_ID.utf8')
period = None

# Function to split into debit and credit columns


def categorize_amount(value):
    # Remove comma for numerical conversion
    value = str(value).replace(',', '')
    if str(value).endswith(" DB"):
        # Debit column
        return float(str(value).replace(" DB", "")), None
    else:
        return None, float(value)  # Credit column

def make_amount_column(value):
    # Remove comma for numerical conversion
    value = str(value).replace(',', '')
    if str(value).endswith(" DB"):
        return float(str(value).replace(" DB", ""))
    else:
        return -1 * float(value)


class BCAEStatement:
    def __init__(self, pdf_doc_path: str, log_level: str = 'WARN'):
        self.pdf_doc_path = pdf_doc_path
        self.headers = {}
        self.headers_area = (72, 312, 162, 576)
        # self.headers_area = (72, 312, 144, 576)               # BCA has problem in OCT-2024
        
        self.transactions = None
        self.transactions_area = (252, 36, 792, 576)
        # self.transactions_area = (234, 36, 792, 576)          # BCA has problem in OCT-2024
        self.transactions_columns = [72, 180, 288, 360, 504]
        
        self.tabula_java_options = ["-Dorg.apache.commons.logging.Log=org.apache.commons.logging.impl.NoOpLog"]

        self.separator = " "
        level = getattr(logging, log_level.upper(), logging.NOTSET)
        logging.basicConfig(level=level)
        logging.Formatter('%(lineno)d-%(message)s')  # Only line number
        self.logger = logging.getLogger(__name__)
        self.logger.setLevel(level)
        if self.logger.hasHandlers():
            self.logger.handlers.clear()

    def _parse_header(self):
        df = tabula.read_pdf(
            self.pdf_doc_path,
            pages=1,
            area=self.headers_area,
            java_options=self.tabula_java_options
        )
        df = df[0].T.reset_index().T.reset_index(drop=True)
        df.columns = ['key', ':', 'val']
        df_records = df.to_dict(orient='records')

        for r in df_records:
            self.headers[r['key'].lower()] = r['val']

        self.headers['period'] = datetime.strptime(
            self.headers['periode'], '%B %Y')
        
    def _get_table(self):
        tables = tabula.read_pdf(self.pdf_doc_path,
                                 pages='all',
                                 area=self.transactions_area,
                                 columns=self.transactions_columns,
                                 multiple_tables=False,
                                 java_options=self.tabula_java_options
                                 )
        df = tables[0].T.reset_index().T.reset_index(drop=True)

        # self.logger.debug("Tabula result %s", df.to_string(index=False))
        return df

    def _parse_transactions(self):
        self.get_header()
        df = self._get_table()
        df.columns = ["tanggal", "keterangan.1",
                      "keterangan.2", "cbg", "mutasi", "saldo"]

        # Replace 'Unnamed' cells with None or NaN
        df = df.map(lambda x: np.nan if isinstance(
            x, str) and "Unnamed" in x else x)

        # Drop 1st row (SALDO AWAL)
        keyword = 'SALDO AWAL'
        # Check if the keyword is in any column of the first row
        if df.iloc[0].astype(str).str.contains(keyword, case=False, na=False).any():
            df = df.iloc[1:]

        # Drop 4 last rows (SALDO AWAL, MUTASI CR, MUTASI DB, SALDO AKHIR)
        df.drop(df.tail(4).index, inplace=True)

        # Define the conversion dictionary
        convert_dict = {
            'tanggal': object,
            "keterangan.1": str,
            "keterangan.2": object,
            # "cbg": str, "mutasi": str, "saldo": str
        }

        df[['keterangan.1', 'keterangan.2']] = df[[
            'keterangan.1', 'keterangan.2']].fillna('')

        # Convert columns using the dictionary
        df = df.astype(convert_dict)

        # Process core logic
        df = self.process(df)

        period = self.headers.get('period')
        year = period.year

        # update date
        df['tanggal'] = df['tanggal'].apply(
            lambda x: datetime.strptime(f"{year}/{x}", '%Y/%d/%m'))

        self.transactions = df.copy()

    def get_header(self):
        self._parse_header()
        return self.headers

    def get_transactions(self):
        self._parse_transactions()
        return self.transactions

    def process(self, df: pd.DataFrame) -> pd.DataFrame:
        # Initialize final output list and working row
        records = []
        draft_record = None 
        finished = False

        # Total number of rows
        rowcount = len(df)
        self.logger.debug("DataFrame row count: %s", rowcount)

        # Loop using index to handle last-row logic properly
        for idx in range(rowcount):
            self.logger.debug("Processing row %d --------------------------------------------", idx)
            row = df.iloc[idx]
            self.logger.debug("%s", row.to_dict())
            # self.logger.debug("Processing row %d: %s", idx, json.dumps(row.to_dict(), default=str, indent=2))

            # If 'tanggal' is not NaN, it's the start of a new record
            if pd.notna(row['tanggal']):
                if draft_record is not None:
                    records.append(draft_record)
                    self.logger.debug("Commit draft_record: %s", draft_record)

                # Start a new draft_record
                draft_record = row.to_dict()
                self.logger.debug("Opening new draft_record: %s", draft_record)

                # # If it's the last row, append immediately
                # if idx == rowcount - 1:
                #     final_rows.append(new_row)
                #     self.logger.debug("Appended final new_row (last row case): %s", new_row)
                #     finished = True

            # If 'tanggal' is NaN, it's a continuation of the previous draft_record
            elif draft_record is not None:
                self.logger.debug("Appending to draft_record['keterangan.2']: %s", row['keterangan.2'])
                draft_record['keterangan.2'] += self.separator + str(row['keterangan.2'])

            else:
                # Log an unexpected state where a continuation appears before any record started
                self.logger.warning("Processing row %d --------------------------------------------", idx)
                self.logger.warning("doc_path=%s", self.pdf_doc_path)
                self.logger.warning("idx=%s, orphan row with no starting 'tanggal': %s", idx, row.to_dict())
                self.logger.warning("Last draft_record: %s", draft_record)

        # ✅ Append the last pending record (if any)
        if draft_record is not None and not finished:
            records.append(draft_record)
            self.logger.debug("Commit last draft_record (after loop): %s", draft_record)

        # Return the new DataFrame
        self.logger.info(f"Produced {len(records)} records")
        return pd.DataFrame(records)

    def get_zoho_import_format(self):
        self._parse_transactions()
        df = self.transactions

        account = self.headers.get('no. rekening')

        df[['withdrawals', 'deposits']] = df['mutasi'].apply(lambda x: pd.Series(categorize_amount(x)))

        # Selected columns
        df['description'] = df['keterangan.1'] + df['keterangan.2'].apply(
            lambda x: self.separator + x if pd.notna(x) and x != '' else '')
        # df['Reference Number'] = df['keterangan.1'] + df['keterangan.2'].apply(lambda x: self.separator + x if pd.notna(x) and x != '' else '')
        df['Reference Number'] = df.apply(
            lambda row: f"{row['tanggal'].strftime('%Y-%d-%m')}-{row.name}", axis=1)
        df['payee'] = df['deposits'].apply(
            lambda x: str(account) if pd.notna(x) else "")
        df = df[["tanggal", "withdrawals", "deposits",
                 'payee', 'description', 'Reference Number']]

        df.columns = ["Date", "Withdrawals", "Deposits",
                      "Payee", "Description", "Reference Number", ]

        return df

    def get_freshbook_import_format(self):
        self._parse_transactions()
        df = self.transactions

        df[['amount']] = df['mutasi'].apply(lambda x: pd.Series(make_amount_column(x)))

        # Initial column mappings
        column_mappings = {
            'tanggal': 'date',
            'saldo': 'balance',
            'keterangan.1': 'note.1',
            'keterangan.2': 'note.2',
            'cbg': 'cbg',
        }

        # Description
        df['description'] = df['keterangan.1'] + df['keterangan.2'].apply(
            lambda x: self.separator + x if pd.notna(x) and x != '' else '')

        # Rename column with initial column mappings
        df.rename(columns=column_mappings, inplace=True)

        # Final column
        df = df[['date', 'description', 'amount', 'balance', 'note.1', 'note.2', 'cbg', ]]

        # Drop duplicates
        df = df.drop_duplicates(ignore_index=True)

        return df

    def get_quickbooks_import_format(self):
        self._parse_transactions()
        df = self.transactions
        
        # # print(df)

        df[['amount']] = df['mutasi'].apply(lambda x: pd.Series(make_amount_column(x))) # type: ignore

        # Initial column mappings
        column_mappings = {
            'tanggal': 'date',
            'saldo': 'balance',
            'keterangan.1': 'note.1',
            'keterangan.2': 'note.2',
            'cbg': 'cbg',
        }

        # Description
        df['description'] = df['keterangan.1'] + df['keterangan.2'].apply(
            lambda x: self.separator + x if pd.notna(x) and x != '' else '')

        # Rename column with initial column mappings
        df.rename(columns=column_mappings, inplace=True)

        # Final column
        df = df[['date', 'description', 'amount', 'balance', 'note.1', 'note.2', 'cbg', ]]

        # Drop duplicates
        # df = df.drop_duplicates()

        return df

    def get_erpnext_import_format(self):
        self._parse_transactions()
        df = self.transactions
        account = self.headers.get('no. rekening')
        currency = self.headers.get('mata uang')
        
        # # print(df)

        df[['withdrawals', 'deposits']] = df['mutasi'].apply(lambda x: pd.Series(categorize_amount(x)))

        # Initial column mappings
        column_mappings = {
            'tanggal': 'Date',
            'saldo': 'balance',
            'keterangan.1': 'note.1',
            'keterangan.2': 'note.2',
            'cbg': 'cbg',
            'withdrawals': 'Withdrawal',
            'deposits': 'Deposit',
        }

        # Description
        df['Description'] = df['keterangan.1'] + df['keterangan.2'].apply(
            lambda x: self.separator + x if pd.notna(x) and x != '' else '')

        df['Reference Number'] = ''
        df['Bank Account'] = account
        df['Currency'] = currency

        # Rename column with initial column mappings
        df.rename(columns=column_mappings, inplace=True)

        # Final column
        df = df[['Date', 'Deposit', 'Withdrawal', 'Description', 'Reference Number', 'Bank Account', 'Currency', ]]

        # Drop duplicates
        # df = df.drop_duplicates()

        return df

locale.setlocale(locale.LC_TIME, 'C')

# # Example usage
# start = "2025-08-31"
# end = "2025-11-30"
# account = "5035148741"
# # account = "4972173031"

# base_document_path = f"/mnt/c/Users/taufi/Documents/TAUFIQIBRAHIM/BANK_STATEMENTS/BCA/{account}"

# df = None
# documents = generate_monthly_filenames(start, end, prefix=account, separator='_')


# # Example usage
# for doc in documents:
#     locale.setlocale(locale.LC_TIME, 'id_ID.utf8')
#     doc_path = os.path.join(base_document_path, doc)
#     # print(f"Reading {doc_path}")
#     bca = BCAEStatement(pdf_doc_path=doc_path, log_level='warn')
#     tmp_df = bca.get_quickbooks_import_format()

#     if df is None:
#         df = tmp_df.copy()
#     else:
#         df = df._append(tmp_df) # type: ignore

# N = 1
# first_and_last = pd.concat([df.head(N), df.tail(N)]) # type: ignore
# first_and_last
# # df.tail(30)
