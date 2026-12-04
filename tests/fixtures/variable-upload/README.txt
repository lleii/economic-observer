Synthetic fixtures, containing no user data.
Stata 114/117/118/119 files were written independently with pandas.DataFrame.to_stata,
in both byte orders. Version 113 was converted from the 114 descriptor layout and
independently reopened with pandas. The GBK fixture replaces a legacy variable label
with GB18030 bytes. XLSX workbooks were written with openpyxl; the XLS variant was
converted from the same workbook with SheetJS BIFF8 output.
The observation sentinel checks that data rows never become search variables.
