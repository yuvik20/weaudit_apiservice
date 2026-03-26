from flask import Blueprint, request, jsonify, Response, send_file
from apps.db.models import Transcription, ClassificationFlags, Classification, CallMetrics
from apps.db.tenant_manager import tenant_session_scope
from apps.routes.auth import token_required, get_request_tenant_id
from apps.services.audit_logger import write_audit_event
from datetime import datetime, timedelta
import logging
import io
import csv
from typing import List, Dict, Any
from sqlalchemy import func

# PDF generation
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter, A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image
from reportlab.lib.enums import TA_CENTER, TA_LEFT

# Excel generation
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils.dataframe import dataframe_to_rows

export_bp = Blueprint('export', __name__)
logger = logging.getLogger(__name__)


def parse_date(date_str):
    """Parse date string to datetime object"""
    if not date_str:
        return None
    try:
        return datetime.strptime(date_str, '%Y-%m-%d')
    except:
        return None


def parse_analysis_type():
    analysis_type = (request.args.get('analysis_type') or 'call').strip().lower()
    return analysis_type if analysis_type in {'call', 'chat', 'email'} else 'call'


def log_export_event(tenant_id: int, event_source: str, description: str):
    current_user = getattr(request, 'current_user', {}) or {}
    actor = current_user.get('email') or current_user.get('user', {}).get('name')
    write_audit_event(
        tenant_id=tenant_id,
        event_type='export',
        event_source=event_source,
        event_description=description,
        created_by=actor,
    )


def get_channel_labels(analysis_type: str):
    if analysis_type == 'email':
        return {
            'noun_plural': 'Emails',
            'noun_singular': 'Email',
            'file_label': 'Email Subject',
            'filename_prefix': 'weaudit_emails',
            'report_title': 'WeAudit - Email Analysis Report',
            'details_title': 'Email Details',
        }
    if analysis_type == 'chat':
        return {
            'noun_plural': 'Chats',
            'noun_singular': 'Chat',
            'file_label': 'Chat Title',
            'filename_prefix': 'weaudit_chats',
            'report_title': 'WeAudit - Chat Analysis Report',
            'details_title': 'Chat Details',
        }
    return {
        'noun_plural': 'Calls',
        'noun_singular': 'Call',
        'file_label': 'Audio File',
        'filename_prefix': 'weaudit_calls',
        'report_title': 'WeAudit - Call Quality Report',
        'details_title': 'Call Details',
    }


def calculate_quality_score_from_ids(classification_ids: List[int]) -> str:
    """
    Keep export quality scoring aligned with analytics.calculate_quality_score().
    Returns: 'high' | 'medium' | 'low'
    """
    if not classification_ids:
        return 'low'

    positive_flags = [1, 2, 3, 4, 6, 7, 8]
    negative_flags = [5, 9]

    positive_count = sum(1 for s in classification_ids if s in positive_flags)
    negative_count = sum(1 for s in classification_ids if s in negative_flags)

    base_score = positive_count * 10 - negative_count * 15

    if base_score >= 50:
        return 'high'
    if base_score >= 30:
        return 'medium'
    return 'low'


def _parse_int(value, default: int, min_value: int, max_value: int) -> int:
    try:
        n = int(value)
        return max(min_value, min(n, max_value))
    except Exception:
        return default


def get_call_data(tenant_id: int, from_date: str, to_date: str, limit: int = 50000, analysis_type: str = 'call') -> List[Dict[str, Any]]:
    """Fetch channel data for export."""
    start_date = parse_date(from_date)
    end_date = parse_date(to_date)

    with tenant_session_scope(tenant_id) as session:
        # Prefer call_start_time when present for accurate date filtering across channels.
        ts_col = func.coalesce(Transcription.call_start_time, Transcription.created_at)
        query = session.query(Transcription).order_by(ts_col.desc())
        query = query.filter(Transcription.analysis_type == analysis_type)
        
        if start_date:
            query = query.filter(ts_col >= start_date)
        if end_date:
            query = query.filter(ts_col <= end_date + timedelta(days=1))
        
        transcriptions = query.limit(limit).all()
        
        # Get classification flags
        trans_ids = [t.transcription_id for t in transcriptions]
        flags_map = {}
        
        if trans_ids:
            flags = session.query(ClassificationFlags).filter(
                ClassificationFlags.transcription_id.in_(trans_ids)
            ).all()
            
            for flag in flags:
                if flag.transcription_id not in flags_map:
                    flags_map[flag.transcription_id] = []
                flags_map[flag.transcription_id].append(flag.classification_id)
        
        # Get classification descriptions
        classifications = session.query(Classification).all()
        class_map = {c.classification_id: c.classification_description for c in classifications}
        
        # Get call metrics
        metrics_map = {}
        if trans_ids:
            metrics = session.query(CallMetrics).filter(
                CallMetrics.transcription_id.in_(trans_ids)
            ).all()
            for m in metrics:
                metrics_map[m.transcription_id] = m
        
        # Build result
        result = []
        for trans in transcriptions:
            flag_ids = flags_map.get(trans.transcription_id, [])
            quality = calculate_quality_score_from_ids(flag_ids)
            flags_desc = ', '.join([class_map.get(fid, '') for fid in flag_ids if fid in class_map])
            
            metrics = metrics_map.get(trans.transcription_id)
            created_ts = trans.call_start_time or trans.created_at
            
            result.append({
                'transcription_id': trans.transcription_id,
                'analysis_type': trans.analysis_type or 'call',
                'agent_name': trans.agent_name or 'Unknown',
                'audio_file': trans.audio_file_name,
                'quality': quality.capitalize(),
                'flags': flags_desc,
                'duration_sec': trans.call_duration_sec or 0,
                'silence_time': metrics.total_silence_time if metrics else 0,
                'talk_over_count': metrics.talk_over_count if metrics else 0,
                'sentiment': metrics.sentiment_label if metrics else 'N/A',
                'created_at': created_ts.strftime('%Y-%m-%d %H:%M') if created_ts else ''
            })
        
        return result


def _quality_label_from_ids(classification_ids: List[int]) -> str:
    return calculate_quality_score_from_ids(classification_ids).capitalize()


def _get_call_details_export_rows(
    *,
    tenant_id: int,
    from_date: str,
    to_date: str,
    limit: int,
    analysis_type: str,
    report: str,
) -> List[Dict[str, Any]]:
    """
    Build rows aligned with the call-details payload used across report pages.
    report:
      - call_details: all rows
      - anomalies: only Low quality rows
      - compliance: all rows + compliance fields
    """
    start_date = parse_date(from_date)
    end_date = parse_date(to_date)

    with tenant_session_scope(tenant_id) as session:
        ts_col = func.coalesce(Transcription.call_start_time, Transcription.created_at)
        query = session.query(Transcription).order_by(ts_col.desc())
        query = query.filter(Transcription.analysis_type == analysis_type)

        if start_date:
            query = query.filter(ts_col >= start_date)
        if end_date:
            query = query.filter(ts_col <= end_date + timedelta(days=1))

        transcriptions = query.limit(limit).all()
        trans_ids = [t.transcription_id for t in transcriptions]

        flags_map: Dict[int, List[int]] = {}
        if trans_ids:
            flags = session.query(ClassificationFlags).filter(
                ClassificationFlags.transcription_id.in_(trans_ids)
            ).all()
            for flag in flags:
                flags_map.setdefault(flag.transcription_id, []).append(flag.classification_id)

        # Resolve descriptions for "reasonForScore"
        class_map: Dict[int, str] = {}
        classifications = session.query(Classification).all()
        for c in classifications:
            class_map[c.classification_id] = c.classification_description

        metrics_map: Dict[int, CallMetrics] = {}
        if trans_ids:
            metrics = session.query(CallMetrics).filter(CallMetrics.transcription_id.in_(trans_ids)).all()
            for m in metrics:
                metrics_map[m.transcription_id] = m

        rows: List[Dict[str, Any]] = []
        for trans in transcriptions:
            ids = flags_map.get(trans.transcription_id, [])
            quality = _quality_label_from_ids(ids)
            if report == 'anomalies' and quality != 'Low':
                continue

            reason = ', '.join([class_map.get(cid, '') for cid in ids if class_map.get(cid)]) or 'No classifications available'
            metrics = metrics_map.get(trans.transcription_id)
            created_ts = trans.call_start_time or trans.created_at

            row: Dict[str, Any] = {
                'transcriptionId': trans.transcription_id,
                'analysisType': trans.analysis_type or 'call',
                'itemName': trans.audio_file_name,
                'agentName': trans.agent_name or 'Unknown',
                'quality': quality,
                'reasonForScore': reason,
                'callDuration': trans.call_duration_sec or 0,
                'createdAt': created_ts.isoformat() if created_ts else None,
                'silenceTime': metrics.total_silence_time if metrics else 0,
                'talkOverCount': metrics.talk_over_count if metrics else 0,
                'talkOverPercentage': metrics.talk_over_percentage if metrics else 0,
                'sentimentScore': metrics.sentiment_score if metrics else None,
                'sentimentLabel': metrics.sentiment_label if metrics else None,
            }

            if report == 'compliance':
                is_compliant = quality in {'High', 'Medium'}
                row['complianceStatus'] = 'Compliant' if is_compliant else 'Non-Compliant'

            rows.append(row)

        return rows


def _get_agent_performance_export(
    *,
    tenant_id: int,
    from_date: str,
    to_date: str,
    limit: int,
    analysis_type: str,
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Returns:
      - agents: summary rows
      - calls: per-call rows
    """
    call_rows = _get_call_details_export_rows(
        tenant_id=tenant_id,
        from_date=from_date,
        to_date=to_date,
        limit=limit,
        analysis_type=analysis_type,
        report='call_details',
    )

    # Group by agent and compute averages
    by_agent: Dict[str, List[Dict[str, Any]]] = {}
    for r in call_rows:
        by_agent.setdefault(r.get('agentName') or 'Unknown', []).append(r)

    agents: List[Dict[str, Any]] = []
    for agent_name, rows in by_agent.items():
        sentiment_vals = [r['sentimentScore'] for r in rows if isinstance(r.get('sentimentScore'), (int, float))]
        silence_vals = [r['silenceTime'] for r in rows if isinstance(r.get('silenceTime'), (int, float))]
        talk_vals = [r['talkOverPercentage'] for r in rows if isinstance(r.get('talkOverPercentage'), (int, float))]

        def _avg(vals: List[float]) -> float:
            return float(sum(vals) / len(vals)) if vals else 0.0

        agents.append({
            'agentName': agent_name,
            'totalCalls': len(rows),
            'avgSentiment': round(_avg(sentiment_vals), 4),
            'avgSilenceTime': round(_avg(silence_vals), 4),
            'avgTalkOverPercentage': round(_avg(talk_vals), 4),
        })

    agents.sort(key=lambda r: (-int(r['totalCalls']), str(r['agentName']).lower()))
    return {'agents': agents, 'calls': call_rows}


@export_bp.route('/csv', methods=['GET'])
@token_required
def export_csv():
    """Disabled: exports are Excel-only."""
    return jsonify({'success': False, 'message': 'CSV export is disabled. Use /export/excel.'}), 410
    try:
        from_date = request.args.get('from_date')
        to_date = request.args.get('to_date')
        limit = _parse_int(request.args.get('limit'), default=50000, min_value=1, max_value=200000)
        tenant_id = get_request_tenant_id()
        analysis_type = parse_analysis_type()
        labels = get_channel_labels(analysis_type)

        data = get_call_data(tenant_id, from_date, to_date, limit=limit, analysis_type=analysis_type)

        
        if not data:
            return jsonify({'success': False, 'message': 'No data found for export'}), 404
        
        # Create CSV in memory
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=[
            'transcription_id', 'agent_name', 'audio_file', 'quality', 
            'flags', 'duration_sec', 'silence_time', 'talk_over_count',
            'sentiment', 'created_at'
        ])
        writer.writeheader()
        writer.writerows(data)
        
        # Create response
        output.seek(0)
        
        filename = f"{labels['filename_prefix']}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        
        log_export_event(
            tenant_id,
            'export.csv',
            f"Exported {labels['noun_plural'].lower()} report as CSV",
        )

        return Response(
            output.getvalue(),
            mimetype='text/csv',
            headers={'Content-Disposition': f'attachment; filename={filename}'}
        )
        
    except Exception as e:
        logger.error(f"CSV export error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Export failed: {str(e)}'}), 500


@export_bp.route('/excel', methods=['GET'])
@token_required
def export_excel():
    """Export channel data as Excel with formatting."""
    try:
        from_date = request.args.get('from_date')
        to_date = request.args.get('to_date')
        limit = _parse_int(request.args.get('limit'), default=50000, min_value=1, max_value=100000)
        tenant_id = get_request_tenant_id()
        analysis_type = parse_analysis_type()
        report = (request.args.get('report') or 'dataset').strip().lower()
        labels = get_channel_labels(analysis_type)

        if report in {'call_details', 'anomalies', 'compliance'}:
            rows = _get_call_details_export_rows(
                tenant_id=tenant_id,
                from_date=from_date,
                to_date=to_date,
                limit=limit,
                analysis_type=analysis_type,
                report=report,
            )
            data = rows
        elif report == 'agent_performance':
            payload = _get_agent_performance_export(
                tenant_id=tenant_id,
                from_date=from_date,
                to_date=to_date,
                limit=limit,
                analysis_type=analysis_type,
            )
            data = payload  # dict -> multi sheet
        else:
            data = get_call_data(tenant_id, from_date, to_date, limit=limit, analysis_type=analysis_type)

        
        if not data:
            return jsonify({'success': False, 'message': 'No data found for export'}), 404
        
        # Create workbook
        wb = Workbook()

        # Multi-sheet export for agent performance
        if isinstance(data, dict) and 'agents' in data and 'calls' in data:
            ws_agents = wb.active
            ws_agents.title = "Agents"
            ws_calls = wb.create_sheet("Calls")

            agents_rows = data.get('agents') or []
            calls_rows = data.get('calls') or []

            def _write_sheet(ws, rows: List[Dict[str, Any]], headers: List[str]):
                header_font = Font(bold=True, color="FFFFFF")
                header_fill = PatternFill(start_color="1A1A2E", end_color="1A1A2E", fill_type="solid")
                header_alignment = Alignment(horizontal='center', vertical='center')
                thin_border = Border(
                    left=Side(style='thin'),
                    right=Side(style='thin'),
                    top=Side(style='thin'),
                    bottom=Side(style='thin')
                )

                for col, header in enumerate(headers, 1):
                    cell = ws.cell(row=1, column=col, value=header)
                    cell.font = header_font
                    cell.fill = header_fill
                    cell.alignment = header_alignment
                    cell.border = thin_border

                for row_num, row_data in enumerate(rows, 2):
                    for col, key in enumerate(headers, 1):
                        value = row_data.get(key)
                        cell = ws.cell(row=row_num, column=col, value=value)
                        cell.border = thin_border
                        cell.alignment = Alignment(vertical='center')

                # best-effort width
                for i, _ in enumerate(headers, 1):
                    ws.column_dimensions[chr(64 + i)].width = 22

            _write_sheet(
                ws_agents,
                agents_rows,
                ['agentName', 'totalCalls', 'avgSentiment', 'avgSilenceTime', 'avgTalkOverPercentage'],
            )
            _write_sheet(
                ws_calls,
                calls_rows,
                [
                    'transcriptionId',
                    'analysisType',
                    'itemName',
                    'agentName',
                    'quality',
                    'reasonForScore',
                    'callDuration',
                    'createdAt',
                    'silenceTime',
                    'talkOverCount',
                    'talkOverPercentage',
                    'sentimentScore',
                    'sentimentLabel',
                ],
            )

            output = io.BytesIO()
            wb.save(output)
            output.seek(0)

            filename = f"{labels['filename_prefix']}_agent_performance_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
            log_export_event(
                tenant_id,
                'export.excel',
                f"Exported {labels['noun_plural'].lower()} agent performance as Excel",
            )
            return send_file(
                output,
                mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                as_attachment=True,
                download_name=filename
            )

        # Default single-sheet export
        ws = wb.active
        title_suffix = f" ({report})" if report and report != 'dataset' else ""
        ws.title = f"{labels['noun_singular']} Report{title_suffix}".strip()[:31]
        
        # Styling
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="1A1A2E", end_color="1A1A2E", fill_type="solid")
        header_alignment = Alignment(horizontal='center', vertical='center')
        
        quality_colors = {
            'High': PatternFill(start_color="22C55E", end_color="22C55E", fill_type="solid"),
            'Medium': PatternFill(start_color="F59E0B", end_color="F59E0B", fill_type="solid"),
            'Low': PatternFill(start_color="EF4444", end_color="EF4444", fill_type="solid")
        }
        
        thin_border = Border(
            left=Side(style='thin'),
            right=Side(style='thin'),
            top=Side(style='thin'),
            bottom=Side(style='thin')
        )
        
        # Headers
        if isinstance(data, list) and data and isinstance(data[0], dict) and 'transcriptionId' in data[0]:
            headers = [
                'transcriptionId',
                'analysisType',
                'itemName',
                'agentName',
                'quality',
                'reasonForScore',
                'callDuration',
                'createdAt',
                'silenceTime',
                'talkOverCount',
                'talkOverPercentage',
                'sentimentScore',
                'sentimentLabel',
            ]
            if report == 'compliance':
                headers.append('complianceStatus')
        else:
            headers = ['ID', 'Agent', labels['file_label'], 'Quality', 'Compliance Flags',
                       'Duration (s)', 'Silence (s)', 'Talk-Over', 'Sentiment', 'Date']
        
        for col, header in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=header)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_alignment
            cell.border = thin_border
        
        # Data rows
        for row_num, row_data in enumerate(data, 2):
            if isinstance(row_data, dict) and 'transcriptionId' in row_data:
                values = [row_data.get(h) for h in headers]
            else:
                values = [
                    row_data['transcription_id'],
                    row_data['agent_name'],
                    row_data['audio_file'],
                    row_data['quality'],
                    row_data['flags'],
                    row_data['duration_sec'],
                    row_data['silence_time'],
                    row_data['talk_over_count'],
                    row_data['sentiment'],
                    row_data['created_at']
                ]

            for col, value in enumerate(values, 1):
                cell = ws.cell(row=row_num, column=col, value=value)
                cell.border = thin_border
                cell.alignment = Alignment(vertical='center')

                # Color code quality column (by header name when possible)
                quality_col = headers.index('quality') + 1 if 'quality' in headers else 4
                if col == quality_col and value in quality_colors:
                    cell.fill = quality_colors[value]
                    cell.font = Font(bold=True, color="FFFFFF")
        
        # Adjust column widths
        if headers and headers[0] == 'transcriptionId':
            for col in range(1, len(headers) + 1):
                ws.column_dimensions[chr(64 + col)].width = 22
        else:
            column_widths = [8, 15, 35, 10, 45, 12, 12, 12, 12, 18]
            for col, width in enumerate(column_widths, 1):
                ws.column_dimensions[chr(64 + col)].width = width
        
        # Save to BytesIO
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        
        filename = f"{labels['filename_prefix']}_{report}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx" if report and report != 'dataset' else f"{labels['filename_prefix']}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
        
        log_export_event(
            tenant_id,
            'export.excel',
            f"Exported {labels['noun_plural'].lower()} report as Excel ({report})" if report and report != 'dataset' else f"Exported {labels['noun_plural'].lower()} report as Excel",
        )

        return send_file(
            output,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True,
            download_name=filename
        )
        
    except Exception as e:
        logger.error(f"Excel export error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Export failed: {str(e)}'}), 500


@export_bp.route('/pdf', methods=['GET'])
@token_required
def export_pdf():
    """Disabled: exports are Excel-only."""
    return jsonify({'success': False, 'message': 'PDF export is disabled. Use /export/excel.'}), 410
    try:
        from_date = request.args.get('from_date')
        to_date = request.args.get('to_date')
        limit = _parse_int(request.args.get('limit'), default=250, min_value=1, max_value=2000)
        tenant_id = get_request_tenant_id()
        analysis_type = parse_analysis_type()
        labels = get_channel_labels(analysis_type)

        data = get_call_data(tenant_id, from_date, to_date, limit=limit, analysis_type=analysis_type)

        
        if not data:
            return jsonify({'success': False, 'message': 'No data found for export'}), 404
        
        # Create PDF in memory
        output = io.BytesIO()
        doc = SimpleDocTemplate(output, pagesize=A4, rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=30)
        
        elements = []
        styles = getSampleStyleSheet()
        
        # Title
        title_style = ParagraphStyle(
            'CustomTitle',
            parent=styles['Heading1'],
            fontSize=20,
            textColor=colors.HexColor('#14b8a6'),
            spaceAfter=20,
            alignment=TA_CENTER
        )
        elements.append(Paragraph(labels['report_title'], title_style))
        
        # Date range
        date_range = f"Report Period: {from_date or 'All'} to {to_date or 'Present'}"
        elements.append(Paragraph(date_range, styles['Normal']))
        elements.append(Paragraph(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}", styles['Normal']))
        elements.append(Spacer(1, 20))
        
        # Summary statistics
        total_calls = len(data)
        high_quality = sum(1 for d in data if d['quality'] == 'High')
        medium_quality = sum(1 for d in data if d['quality'] == 'Medium')
        low_quality = sum(1 for d in data if d['quality'] == 'Low')
        
        summary_data = [
            ['Summary Statistics', ''],
            [f"Total {labels['noun_plural']}", str(total_calls)],
            ['High Quality', f"{high_quality} ({high_quality/total_calls*100:.1f}%)" if total_calls > 0 else "0"],
            ['Medium Quality', f"{medium_quality} ({medium_quality/total_calls*100:.1f}%)" if total_calls > 0 else "0"],
            ['Low Quality', f"{low_quality} ({low_quality/total_calls*100:.1f}%)" if total_calls > 0 else "0"],
        ]
        
        summary_table = Table(summary_data, colWidths=[150, 150])
        summary_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1A1A2E')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, 0), 12),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
            ('BACKGROUND', (0, 1), (-1, -1), colors.HexColor('#F8F9FA')),
            ('GRID', (0, 0), (-1, -1), 1, colors.HexColor('#E0E0E0')),
            ('FONTSIZE', (0, 1), (-1, -1), 10),
            ('PADDING', (0, 0), (-1, -1), 8),
        ]))
        elements.append(summary_table)
        elements.append(Spacer(1, 30))
        
        # Detail table
        elements.append(Paragraph(labels['details_title'], styles['Heading2']))
        elements.append(Spacer(1, 10))
        
        # Table data
        table_data = [['ID', 'Agent', 'Quality', 'Duration', 'Sentiment', 'Date']]
        
        for row in data[:50]:  # Limit to 50 rows for readability
            table_data.append([
                str(row['transcription_id']),
                row['agent_name'][:15],
                row['quality'],
                f"{row['duration_sec']}s",
                row['sentiment'],
                row['created_at']
            ])
        
        detail_table = Table(table_data, colWidths=[40, 80, 60, 60, 70, 100])
        detail_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1A1A2E')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, 0), 9),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 10),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#E0E0E0')),
            ('FONTSIZE', (0, 1), (-1, -1), 8),
            ('PADDING', (0, 0), (-1, -1), 6),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F8F9FA')]),
        ]))
        
        # Color code quality cells
        for i, row in enumerate(data[:50], 1):
            quality = row['quality']
            if quality == 'High':
                detail_table.setStyle(TableStyle([('BACKGROUND', (2, i), (2, i), colors.HexColor('#22C55E'))]))
            elif quality == 'Medium':
                detail_table.setStyle(TableStyle([('BACKGROUND', (2, i), (2, i), colors.HexColor('#F59E0B'))]))
            elif quality == 'Low':
                detail_table.setStyle(TableStyle([('BACKGROUND', (2, i), (2, i), colors.HexColor('#EF4444'))]))
        
        elements.append(detail_table)
        
        # Build PDF
        doc.build(elements)
        output.seek(0)
        
        filename = f"{labels['filename_prefix']}_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
        
        log_export_event(
            tenant_id,
            'export.pdf',
            f"Exported {labels['noun_plural'].lower()} report as PDF",
        )

        return send_file(
            output,
            mimetype='application/pdf',
            as_attachment=True,
            download_name=filename
        )
        
    except Exception as e:
        logger.error(f"PDF export error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Export failed: {str(e)}'}), 500


@export_bp.route('/agent-report/<agent_name>', methods=['GET'])
@token_required
def export_agent_report(agent_name):
    """Disabled: exports are Excel-only."""
    return jsonify({'success': False, 'message': 'Agent report export is disabled. Use /export/excel.'}), 410
    try:
        from_date = request.args.get('from_date')
        to_date = request.args.get('to_date')
        tenant_id = get_request_tenant_id()
        analysis_type = parse_analysis_type()
        labels = get_channel_labels(analysis_type)

        # Get all data and filter by agent
        all_data = get_call_data(tenant_id, from_date, to_date, analysis_type=analysis_type)

        data = [d for d in all_data if d['agent_name'].lower() == agent_name.lower()]
        
        if not data:
            return jsonify({'success': False, 'message': f'No data found for agent: {agent_name}'}), 404
        
        # Create PDF
        output = io.BytesIO()
        doc = SimpleDocTemplate(output, pagesize=A4, rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=30)
        
        elements = []
        styles = getSampleStyleSheet()
        
        # Title
        title_style = ParagraphStyle(
            'CustomTitle',
            parent=styles['Heading1'],
            fontSize=18,
            textColor=colors.HexColor('#14b8a6'),
            spaceAfter=20,
            alignment=TA_CENTER
        )
        elements.append(Paragraph(f"{labels['noun_singular']} Agent Performance Report: {agent_name}", title_style))
        elements.append(Paragraph(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}", styles['Normal']))
        elements.append(Spacer(1, 20))
        
        # Agent metrics
        total_calls = len(data)
        high_quality = sum(1 for d in data if d['quality'] == 'High')
        avg_duration = sum(d['duration_sec'] for d in data) / total_calls if total_calls > 0 else 0
        avg_silence = sum(d['silence_time'] for d in data) / total_calls if total_calls > 0 else 0
        
        metrics_data = [
            ['Metric', 'Value'],
            [f"Total {labels['noun_plural']}", str(total_calls)],
            ['High Quality Rate', f"{high_quality/total_calls*100:.1f}%" if total_calls > 0 else "N/A"],
            ['Average Duration', f"{avg_duration:.0f} seconds"],
            ['Average Silence', f"{avg_silence:.0f} seconds"],
        ]
        
        metrics_table = Table(metrics_data, colWidths=[150, 150])
        metrics_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1A1A2E')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('GRID', (0, 0), (-1, -1), 1, colors.HexColor('#E0E0E0')),
            ('PADDING', (0, 0), (-1, -1), 8),
        ]))
        elements.append(metrics_table)
        
        # Build PDF
        doc.build(elements)
        output.seek(0)
        
        filename = f"{analysis_type}_agent_report_{agent_name}_{datetime.now().strftime('%Y%m%d')}.pdf"
        
        log_export_event(
            tenant_id,
            'export.agent-report',
            f"Exported agent performance report for {agent_name}",
        )

        return send_file(
            output,
            mimetype='application/pdf',
            as_attachment=True,
            download_name=filename
        )
        
    except Exception as e:
        logger.error(f"Agent report export error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Export failed: {str(e)}'}), 500
