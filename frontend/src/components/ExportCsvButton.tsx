import React from 'react';
import { Download } from 'lucide-react';
import { downloadCsv } from '../services/api';

interface ExportCsvButtonProps {
  filename: string;
  data: any[];
  columns: { key: string; label: string }[];
  className?: string;
  label?: string;
}

export const ExportCsvButton: React.FC<ExportCsvButtonProps> = ({
  filename,
  data,
  columns,
  className = '',
  label = 'Export CSV',
}) => {
  const handleExport = () => {
    if (!data || data.length === 0) {
      alert('No data to export.');
      return;
    }

    // Build CSV Header
    const headers = columns.map((c) => `"${c.label.replace(/"/g, '""')}"`).join(',');

    // Build CSV Rows
    const rows = data.map((item) => {
      return columns
        .map((c) => {
          let val = item[c.key];
          if (val === null || val === undefined) val = '';
          if (typeof val === 'object') val = JSON.stringify(val);
          return `"${String(val).replace(/"/g, '""')}"`;
        })
        .join(',');
    });

    const csvContent = [headers, ...rows].join('\r\n');
    downloadCsv(filename.endsWith('.csv') ? filename : `${filename}.csv`, csvContent);
  };

  return (
    <button
      onClick={handleExport}
      disabled={!data || data.length === 0}
      className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 hover:border-slate-600 transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${className}`}
      title="Download table data in CSV format"
    >
      <Download className="w-3.5 h-3.5 text-brand-400" />
      <span>{label}</span>
    </button>
  );
};
