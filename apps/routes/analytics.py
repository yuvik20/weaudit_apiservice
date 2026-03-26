from flask import Blueprint, request, jsonify
from sqlalchemy.orm import Session
from sqlalchemy import func, case, text, or_
from apps.db.models import Transcription, ClassificationFlags, Classification, CallMetrics
from apps.db.tenant_manager import tenant_session_scope
from apps.routes.auth import token_required, get_request_tenant_id
from apps.services.audit_logger import write_audit_event
from datetime import datetime, timedelta
import logging

analytics_bp = Blueprint('analytics', __name__)
logger = logging.getLogger(__name__)


def _current_actor():
    current_user = getattr(request, 'current_user', {}) or {}
    return current_user.get('email') or current_user.get('user', {}).get('name')

# Input validation helpers
def validate_date_range(from_date: str, to_date: str, max_days: int = 365):
    """Validate date range parameters."""
    start = parse_date(from_date)
    end = parse_date(to_date)
    
    if start and end and start > end:
        return False, "from_date must be before to_date"
    
    if start and end:
        days_diff = (end - start).days
        if days_diff > max_days:
            return False, f"Date range cannot exceed {max_days} days"
    
    return True, None


def validate_pagination(page: int, per_page: int, max_per_page: int = 100):
    """Validate pagination parameters."""
    if page < 1:
        return False, "Page number must be at least 1"
    if per_page < 1 or per_page > max_per_page:
        return False, f"Per page must be between 1 and {max_per_page}"
    return True, None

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


def apply_analysis_type_filter(query, analysis_type: str):
    return query.filter(Transcription.analysis_type == analysis_type)


def _effective_timestamp_col():
    """
    Use the best available timestamp for date filtering/grouping.
    For chat/email we set call_start_time during upload; for calls it may be null, so we fall back to created_at.
    """
    return func.coalesce(Transcription.call_start_time, Transcription.created_at)

# Evaluation domain mapping: classification_id -> (domain_key, sub_metric_key, is_positive)
# is_positive False = presence of this flag is a negative (e.g. abuse detected)
CLASSIFICATION_TO_DOMAIN = {
    1: ('processAdherence', 'openingClosingProtocols', True),
    2: ('compliance', 'mandatoryDisclosures', True),
    3: ('processAdherence', 'openingClosingProtocols', True),
    4: ('compliance', 'regulatoryScripts', True),
    5: ('processAdherence', 'escalationHandling', True),
    6: ('toneAndBehavior', 'empathy', True),
    7: ('toneAndBehavior', 'clarity', True),
    8: ('toneAndBehavior', 'professionalism', True),
    9: ('compliance', 'personalInfoHandling', True),
    10: ('toneAndBehavior', 'politeness', True),
    11: ('toneAndBehavior', 'abuseDetected', False),
    12: ('toneAndBehavior', 'deescalationAttempted', True),
    13: ('compliance', 'forbiddenPhraseUsed', False),
    14: ('compliance', 'regulatoryScriptPresent', True),
    15: ('compliance', 'contractualObligationMet', True),
    16: ('processAdherence', 'identityVerification', True),
    17: ('processAdherence', 'escalationProtocolFollowed', True),
    18: ('processAdherence', 'documentationSteps', True),
    19: ('commercialIntegrity', 'missellingDetected', False),
    20: ('commercialIntegrity', 'overpromising', False),
    21: ('commercialIntegrity', 'offerDeviation', False),
    22: ('commercialIntegrity', 'pricingConsistency', True),
}


def build_evaluation_domains(classification_ids):
    """Build evaluation domain structure from list of classification IDs (present flags)."""
    domains = {
        'toneAndBehavior': {'empathy': False, 'politeness': False, 'abuseDetected': False, 'deescalationAttempted': False, 'clarity': False, 'professionalism': False},
        'compliance': {'mandatoryDisclosures': False, 'forbiddenPhraseUsed': False, 'regulatoryScriptPresent': False, 'contractualObligationMet': False, 'regulatoryScripts': False, 'personalInfoHandling': False},
        'processAdherence': {'identityVerification': False, 'openingClosingProtocols': False, 'escalationHandling': False, 'documentationSteps': False, 'escalationProtocolFollowed': False},
        'commercialIntegrity': {'missellingDetected': False, 'overpromising': False, 'offerDeviation': False, 'pricingConsistency': False},
    }
    for cid in classification_ids or []:
        t = CLASSIFICATION_TO_DOMAIN.get(cid)
        if not t:
            continue
        domain_key, sub_key, is_positive = t
        if domain_key not in domains or sub_key not in domains[domain_key]:
            continue
        # Presence of flag: for positive metrics True = pass; for negative metrics True = fail (we still set True so UI can show "detected")
        domains[domain_key][sub_key] = True
    return domains


def calculate_quality_score(classification_flags):
    """Calculate quality score based on classification flags"""
    if not classification_flags:
        return 'low'
    
    # Get classification scores
    scores = [cf.classification_id for cf in classification_flags]
    
    # Positive indicators (higher score)
    positive_flags = [1, 2, 3, 4, 6, 7, 8]  # greetings, disclaimer, closing, script, empathy, clarity, professionalism
    
    # Negative indicators (lower score)
    negative_flags = [5, 9]  # permission/hold issues, personal info issues
    
    positive_count = sum(1 for s in scores if s in positive_flags)
    negative_count = sum(1 for s in scores if s in negative_flags)
    
    # Calculate score
    base_score = positive_count * 10 - negative_count * 15
    
    if base_score >= 50:
        return 'high'
    elif base_score >= 30:
        return 'medium'
    else:
        return 'low'

@analytics_bp.route('/analytics-graph', methods=['GET'])
@token_required
def analytics_graph():
    try:
        from_date = request.args.get('from_date')
        to_date = request.args.get('to_date')
        analysis_type = parse_analysis_type()
        
        # Validate date range
        valid, error = validate_date_range(from_date, to_date)
        if not valid:
            return jsonify({'success': False, 'message': error}), 400
        
        start_date = parse_date(from_date) if from_date else None
        end_date = parse_date(to_date) if to_date else None
        
        tenant_id = get_request_tenant_id()
        with tenant_session_scope(tenant_id) as session:
            ts_col = _effective_timestamp_col()
            # Base query
            query = session.query(
                Transcription.transcription_id,
                ts_col,
                ClassificationFlags.classification_id
            ).join(
                ClassificationFlags,
                Transcription.transcription_id == ClassificationFlags.transcription_id,
                isouter=True
            )
            query = apply_analysis_type_filter(query, analysis_type)
            
            # Apply date filters
            if start_date:
                query = query.filter(ts_col >= start_date)
            if end_date:
                query = query.filter(ts_col <= end_date + timedelta(days=1))
            
            results = query.all()
            
            # Group by date and calculate quality
            date_quality_map = {}
            
            for transcription_id, created_at, classification_id in results:
                date_key = created_at.date().isoformat() if created_at else None
                if not date_key:
                    continue
                
                if date_key not in date_quality_map:
                    date_quality_map[date_key] = {
                        'total': set(),
                        'high': set(),
                        'medium': set(),
                        'low': set()
                    }
                
                date_quality_map[date_key]['total'].add(transcription_id)
            
            # Get classification flags for each transcription
            transcription_ids = set()
            for date_data in date_quality_map.values():
                transcription_ids.update(date_data['total'])
            
            if transcription_ids:
                flags_query = session.query(
                    ClassificationFlags.transcription_id,
                    ClassificationFlags.classification_id
                ).filter(
                    ClassificationFlags.transcription_id.in_(transcription_ids)
                ).all()
                
                flags_map = {}
                for tid, cid in flags_query:
                    if tid not in flags_map:
                        flags_map[tid] = []
                    flags_map[tid].append(cid)
                
                # Classify each transcription
                for date_key, data in date_quality_map.items():
                    for tid in data['total']:
                        flags = flags_map.get(tid, [])
                        quality = calculate_quality_score([type('obj', (object,), {'classification_id': cid})() for cid in flags])
                        
                        if quality == 'high':
                            data['high'].add(tid)
                        elif quality == 'medium':
                            data['medium'].add(tid)
                        else:
                            data['low'].add(tid)
            
            # Format response
            total_calls = []
            high_quality_calls = []
            medium_quality_calls = []
            low_quality_calls = []
            
            for date_key in sorted(date_quality_map.keys()):
                data = date_quality_map[date_key]
                total_calls.append({
                    'date': date_key,
                    'value': len(data['total'])
                })
                high_quality_calls.append({
                    'date': date_key,
                    'value': len(data['high'])
                })
                medium_quality_calls.append({
                    'date': date_key,
                    'value': len(data['medium'])
                })
                low_quality_calls.append({
                    'date': date_key,
                    'value': len(data['low'])
                })
            
            return jsonify({
                'success': True,
                'data': {
                    'totalCalls': total_calls,
                    'highQualityCalls': high_quality_calls,
                    'mediumQualityCalls': medium_quality_calls,
                    'lowQualityCalls': low_quality_calls
                }
            }), 200
            
    except Exception as e:
        logger.error(f"Error in analytics_graph: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Failed to fetch analytics graph: {str(e)}'
        }), 500

@analytics_bp.route('/call-details', methods=['GET'])
@token_required
def call_details():
    try:
        page = int(request.args.get('pageNo', 1))
        per_page = int(request.args.get('per_page', 10))
        from_date = request.args.get('from_date')
        to_date = request.args.get('to_date')
        search = (request.args.get('search') or '').strip()
        analysis_type = parse_analysis_type()
        
        # Validate pagination
        valid, error = validate_pagination(page, per_page)
        if not valid:
            return jsonify({'success': False, 'message': error}), 400
        
        # Validate date range
        valid, error = validate_date_range(from_date, to_date)
        if not valid:
            return jsonify({'success': False, 'message': error}), 400
        
        start_date = parse_date(from_date) if from_date else None
        end_date = parse_date(to_date) if to_date else None
        
        tenant_id = get_request_tenant_id()
        with tenant_session_scope(tenant_id) as session:
            ts_col = _effective_timestamp_col()
            # Base query
            query = session.query(Transcription).order_by(ts_col.desc())
            query = apply_analysis_type_filter(query, analysis_type)
            
            # Apply date filters
            if start_date:
                query = query.filter(ts_col >= start_date)
            if end_date:
                query = query.filter(ts_col <= end_date + timedelta(days=1))

            # Transcript search filter
            if search:
                like_term = f"%{search}%"
                query = query.filter(or_(
                    Transcription.audio.ilike(like_term),
                    Transcription.audio_file_name.ilike(like_term),
                    Transcription.agent_name.ilike(like_term)
                ))
            
            # Get total count
            total = query.count()
            
            # Paginate
            offset = (page - 1) * per_page
            transcriptions = query.offset(offset).limit(per_page).all()
            
            # Get classification flags for these transcriptions
            transcription_ids = [t.transcription_id for t in transcriptions]
            flags_map = {}
            metrics_map = {}
            
            if transcription_ids:
                flags = session.query(ClassificationFlags).filter(
                    ClassificationFlags.transcription_id.in_(transcription_ids)
                ).all()
                
                for flag in flags:
                    if flag.transcription_id not in flags_map:
                        flags_map[flag.transcription_id] = []
                    flags_map[flag.transcription_id].append(flag.classification_id)
                
                # Get call metrics for all transcriptions
                metrics = session.query(CallMetrics).filter(
                    CallMetrics.transcription_id.in_(transcription_ids)
                ).all()
                
                for m in metrics:
                    metrics_map[m.transcription_id] = m

                # Get tags for all transcriptions
                tags_map = {}
                if transcription_ids:
                    tag_rows = session.execute(
                        text("""
                            SELECT transcription_id, tag
                            FROM winaudit.call_tags
                            WHERE transcription_id = ANY(:ids)
                        """),
                        {'ids': transcription_ids}
                    ).mappings().all()
                    for tr in tag_rows:
                        tid = int(tr['transcription_id'])
                        tags_map.setdefault(tid, []).append(tr['tag'])
            
            # Format response
            call_details = []
            for trans in transcriptions:
                flags = flags_map.get(trans.transcription_id, [])
                quality = calculate_quality_score([type('obj', (object,), {'classification_id': cid})() for cid in flags])
                
                # Get classification descriptions
                if flags:
                    classifications = session.query(Classification).filter(
                        Classification.classification_id.in_(flags)
                    ).all()
                    reason_for_score = ', '.join([c.classification_description for c in classifications])
                else:
                    reason_for_score = 'No classifications available'
                
                # Get call metrics
                metrics = metrics_map.get(trans.transcription_id)
                
                evaluation_domains = build_evaluation_domains(flags)
                
                call_details.append({
                    'transcriptionId': trans.transcription_id,
                    'analysisType': trans.analysis_type or 'call',
                    'itemName': trans.audio_file_name,
                    'telecallerId': trans.agent_name or 'Unknown',
                    'agentName': trans.agent_name or 'Unknown',
                    'quality': quality,
                    'reasonForScore': reason_for_score,
                    'evaluationDomains': evaluation_domains,
                    'transcript': trans.audio,
                    'diarization': trans.diarization or '',
                    'audioFileName': trans.audio_file_name,
                    'callDuration': trans.call_duration_sec,
                    'callStartTime': trans.call_start_time.isoformat() if trans.call_start_time else None,
                    'createdAt': trans.created_at.isoformat() if trans.created_at else None,
                    # Call metrics
                    'silenceTime': metrics.total_silence_time if metrics else 0,
                    'silenceCount': metrics.silence_count if metrics else 0,
                    'talkOverCount': metrics.talk_over_count if metrics else 0,
                    'talkOverPercentage': metrics.talk_over_percentage if metrics else 0,
                    'sentimentScore': metrics.sentiment_score if metrics else None,
                    'sentimentLabel': metrics.sentiment_label if metrics else None,
                    'emotionScores': metrics.emotion_scores if metrics else None,
                    'tags': tags_map.get(trans.transcription_id, []),
                })
            
            total_pages = (total + per_page - 1) // per_page
            return jsonify({
                'success': True,
                'data': {
                    'callDetails': call_details,
                    'pagination': {
                        'currentPage': page,
                        'totalPages': total_pages,
                        'total': total,
                        'perPage': per_page,
                        'hasNextPage': page < total_pages,
                        'hasPreviousPage': page > 1
                    }
                }
            }), 200
            
    except Exception as e:
        logger.error(f"Error in call_details: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Failed to fetch call details: {str(e)}'
        }), 500

@analytics_bp.route('/days-quality', methods=['GET'])
@token_required
def days_quality():
    try:
        from_date = request.args.get('from_date')
        to_date = request.args.get('to_date')
        analysis_type = parse_analysis_type()
        
        # Validate date range
        valid, error = validate_date_range(from_date, to_date)
        if not valid:
            return jsonify({'success': False, 'message': error}), 400
        
        start_date = parse_date(from_date) if from_date else None
        end_date = parse_date(to_date) if to_date else None
        
        tenant_id = get_request_tenant_id()
        with tenant_session_scope(tenant_id) as session:
            ts_col = _effective_timestamp_col()
            # Get all transcriptions in date range
            query = session.query(Transcription)
            query = apply_analysis_type_filter(query, analysis_type)
            
            if start_date:
                query = query.filter(ts_col >= start_date)
            if end_date:
                query = query.filter(ts_col <= end_date + timedelta(days=1))
            
            transcriptions = query.all()
            transcription_ids = [t.transcription_id for t in transcriptions]
            
            # Get all classification flags
            flags_map = {}
            if transcription_ids:
                flags = session.query(ClassificationFlags).filter(
                    ClassificationFlags.transcription_id.in_(transcription_ids)
                ).all()
                
                for flag in flags:
                    if flag.transcription_id not in flags_map:
                        flags_map[flag.transcription_id] = []
                    flags_map[flag.transcription_id].append(flag.classification_id)
            
            # Group by date
            date_stats = {}
            
            for trans in transcriptions:
                effective_ts = trans.call_start_time or trans.created_at
                date_key = effective_ts.date().isoformat() if effective_ts else None
                if not date_key:
                    continue
                
                if date_key not in date_stats:
                    date_stats[date_key] = {
                        'total': 0,
                        'high': 0,
                        'medium': 0,
                        'low': 0
                    }
                
                date_stats[date_key]['total'] += 1
                
                flags = flags_map.get(trans.transcription_id, [])
                quality = calculate_quality_score([type('obj', (object,), {'classification_id': cid})() for cid in flags])
                date_stats[date_key][quality] += 1
            
            # Format response
            quality_trends = []
            call_stats = {
                'totalCalls': 0,
                'highQualityCalls': 0,
                'mediumQualityCalls': 0,
                'lowQualityCalls': 0
            }
            
            for date_key in sorted(date_stats.keys()):
                stats = date_stats[date_key]
                total = stats['total']
                
                call_stats['totalCalls'] += total
                call_stats['highQualityCalls'] += stats['high']
                call_stats['mediumQualityCalls'] += stats['medium']
                call_stats['lowQualityCalls'] += stats['low']
                
                quality_trends.append({
                    'date': date_key,
                    'highQualityPercent': round((stats['high'] / total * 100) if total > 0 else 0, 2),
                    'mediumQualityPercent': round((stats['medium'] / total * 100) if total > 0 else 0, 2),
                    'lowQualityPercent': round((stats['low'] / total * 100) if total > 0 else 0, 2)
                })
            
            return jsonify({
                'success': True,
                'data': {
                    'callStats': call_stats,
                    'qualityTrends': quality_trends
                }
            }), 200
            
    except Exception as e:
        logger.error(f"Error in days_quality: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Failed to fetch quality trends: {str(e)}'
        }), 500


@analytics_bp.route('/call-metrics/<int:transcription_id>', methods=['GET'])
@token_required
def get_call_metrics(transcription_id):
    """Get detailed call metrics for a specific transcription."""
    try:
        tenant_id = get_request_tenant_id()
        with tenant_session_scope(tenant_id) as session:
            # Get metrics
            metrics = session.query(CallMetrics).filter_by(
                transcription_id=transcription_id
            ).first()
            
            if not metrics:
                return jsonify({
                    'success': True,
                    'data': {
                        'transcriptionId': transcription_id,
                        'totalSilenceTime': 0,
                        'silenceCount': 0,
                        'talkOverCount': 0,
                        'talkOverPercentage': 0,
                        'speakerTalkTimes': None,
                        'sentimentScore': None,
                        'sentimentLabel': 'neutral',
                        'emotionScores': None
                    }
                }), 200
            
            return jsonify({
                'success': True,
                'data': {
                    'transcriptionId': metrics.transcription_id,
                    'totalSilenceTime': metrics.total_silence_time or 0,
                    'silenceCount': metrics.silence_count or 0,
                    'talkOverCount': metrics.talk_over_count or 0,
                    'talkOverPercentage': metrics.talk_over_percentage or 0,
                    'speakerTalkTimes': metrics.speaker_talk_times,
                    'sentimentScore': metrics.sentiment_score,
                    'sentimentLabel': metrics.sentiment_label or 'neutral',
                    'emotionScores': metrics.emotion_scores
                }
            }), 200
            
    except Exception as e:
        logger.error(f"Error fetching call metrics: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Failed to fetch call metrics: {str(e)}'
        }), 500


@analytics_bp.route('/call-metrics-summary', methods=['GET'])
@token_required
def get_call_metrics_summary():
    """Get aggregated call metrics summary for date range."""
    try:
        from_date = request.args.get('from_date')
        to_date = request.args.get('to_date')
        analysis_type = parse_analysis_type()
        
        start_date = parse_date(from_date) if from_date else None
        end_date = parse_date(to_date) if to_date else None
        
        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing from token'}), 401

        with tenant_session_scope(tenant_id) as session:
            ts_col = _effective_timestamp_col()
            # Build query for metrics with date filtering via transcription
            query = session.query(
                func.avg(CallMetrics.total_silence_time).label('avg_silence'),
                func.avg(CallMetrics.talk_over_count).label('avg_talk_over'),
                func.avg(CallMetrics.talk_over_percentage).label('avg_talk_over_pct'),
                func.avg(CallMetrics.sentiment_score).label('avg_sentiment'),
                func.count(case((CallMetrics.sentiment_label == 'positive', 1))).label('positive_count'),
                func.count(case((CallMetrics.sentiment_label == 'negative', 1))).label('negative_count'),
                func.count(case((CallMetrics.sentiment_label == 'neutral', 1))).label('neutral_count'),
                func.count(CallMetrics.transcription_id).label('total_count')
            ).join(
                Transcription,
                CallMetrics.transcription_id == Transcription.transcription_id
            )
            query = apply_analysis_type_filter(query, analysis_type)
            
            if start_date:
                query = query.filter(ts_col >= start_date)
            if end_date:
                query = query.filter(ts_col <= end_date + timedelta(days=1))
            
            result = query.first()
            
            total = result.total_count or 0
            
            return jsonify({
                'success': True,
                'data': {
                    'avgSilenceTime': round(result.avg_silence or 0, 1),
                    'avgTalkOverCount': round(result.avg_talk_over or 0, 1),
                    'avgTalkOverPercentage': round(result.avg_talk_over_pct or 0, 1),
                    'avgSentimentScore': round(result.avg_sentiment or 0, 1),
                    'sentimentDistribution': {
                        'positive': result.positive_count or 0,
                        'negative': result.negative_count or 0,
                        'neutral': result.neutral_count or 0
                    },
                    'totalCalls': total
                }
            }), 200
            
    except Exception as e:
        logger.error(f"Error fetching call metrics summary: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Failed to fetch call metrics summary: {str(e)}'
        }), 500


@analytics_bp.route('/sentiment-trend', methods=['GET'])
@token_required
def sentiment_trend():
    """
    Time series of sentiment counts over time.
    Returns per-day counts: positive, negative, neutral.
    """
    try:
        from_date = request.args.get('from_date')
        to_date = request.args.get('to_date')
        analysis_type = parse_analysis_type()

        valid, error = validate_date_range(from_date, to_date)
        if not valid:
            return jsonify({'success': False, 'message': error}), 400

        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        start = parse_date(from_date)
        end = parse_date(to_date)
        end_exclusive = end + timedelta(days=1) if end else None

        with tenant_session_scope(tenant_id) as session:
            base_date = func.date(func.coalesce(Transcription.call_start_time, Transcription.created_at)).label('day')

            q = (
                session.query(
                    base_date,
                    func.count(case((CallMetrics.sentiment_label == 'positive', 1))).label('positive'),
                    func.count(case((CallMetrics.sentiment_label == 'negative', 1))).label('negative'),
                    func.count(case((CallMetrics.sentiment_label == 'neutral', 1))).label('neutral'),
                )
                .join(CallMetrics, CallMetrics.transcription_id == Transcription.transcription_id)
            )
            q = apply_analysis_type_filter(q, analysis_type)

            if start:
                q = q.filter(func.coalesce(Transcription.call_start_time, Transcription.created_at) >= start)
            if end_exclusive:
                q = q.filter(func.coalesce(Transcription.call_start_time, Transcription.created_at) < end_exclusive)

            q = q.group_by(base_date).order_by(base_date.asc())

            rows = q.all()
            data = [
                {
                    'date': r.day.isoformat() if r.day else None,
                    'positive': int(r.positive or 0),
                    'negative': int(r.negative or 0),
                    'neutral': int(r.neutral or 0),
                }
                for r in rows
                if r.day
            ]

            return jsonify({'success': True, 'data': data}), 200
    except Exception as e:
        logger.error(f"Error in sentiment_trend: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to fetch sentiment trend: {str(e)}'}), 500


@analytics_bp.route('/calls/<int:transcription_id>/notes', methods=['GET'])
@token_required
def get_call_notes(transcription_id: int):
    try:
        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        with tenant_session_scope(tenant_id) as session:
            rows = session.execute(
                text("""
                    SELECT
                        n.note_id,
                        n.transcription_id,
                        n.user_id,
                        n.note_text,
                        n.timestamp_sec,
                        n.created_at,
                        u.name AS user_name,
                        u.email AS user_email
                    FROM winaudit.call_notes n
                    LEFT JOIN winaudit.users u ON u.id = n.user_id
                    WHERE n.transcription_id = :transcription_id
                    ORDER BY n.created_at ASC, n.note_id ASC
                """),
                {'transcription_id': transcription_id}
            ).mappings().all()

            data = [
                {
                    'note_id': int(r['note_id']),
                    'transcription_id': int(r['transcription_id']),
                    'user_id': int(r['user_id']) if r['user_id'] is not None else None,
                    'note_text': r['note_text'],
                    'timestamp_sec': int(r['timestamp_sec']) if r['timestamp_sec'] is not None else None,
                    'created_at': r['created_at'].isoformat() if r['created_at'] else None,
                    'user_name': r['user_name'],
                    'user_email': r['user_email'],
                }
                for r in rows
            ]
            return jsonify({'success': True, 'data': data}), 200
    except Exception as e:
        logger.error(f"Error in get_call_notes: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to fetch call notes: {str(e)}'}), 500


@analytics_bp.route('/calls/<int:transcription_id>/notes', methods=['POST'])
@token_required
def create_call_note(transcription_id: int):
    try:
        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        body = request.json or {}
        note_text = (body.get('note_text') or '').strip()
        if not note_text:
            return jsonify({'success': False, 'message': 'note_text is required'}), 400

        timestamp_sec = body.get('timestamp_sec')
        if timestamp_sec is not None:
            try:
                timestamp_sec = int(timestamp_sec)
            except (TypeError, ValueError):
                timestamp_sec = None

        current_user = getattr(request, 'current_user', {}) or {}
        user_id = current_user.get('user', {}).get('id')
        try:
            user_id = int(user_id) if user_id is not None else None
        except (TypeError, ValueError):
            user_id = None

        with tenant_session_scope(tenant_id) as session:
            row = session.execute(
                text("""
                    INSERT INTO winaudit.call_notes (transcription_id, user_id, note_text, timestamp_sec)
                    VALUES (:transcription_id, :user_id, :note_text, :timestamp_sec)
                    RETURNING note_id, transcription_id, user_id, note_text, timestamp_sec, created_at
                """),
                {
                    'transcription_id': transcription_id,
                    'user_id': user_id,
                    'note_text': note_text,
                    'timestamp_sec': timestamp_sec,
                }
            ).mappings().first()
            write_audit_event(
                tenant_id=tenant_id,
                event_type='user_change',
                event_source='analytics.note.create',
                event_description=f"Added note to transcription {transcription_id}",
                created_by=_current_actor(),
                session=session,
            )
            session.commit()

            return jsonify({
                'success': True,
                'message': 'Note added',
                'data': {
                    'note_id': int(row['note_id']),
                    'transcription_id': int(row['transcription_id']),
                    'user_id': int(row['user_id']) if row['user_id'] is not None else None,
                    'note_text': row['note_text'],
                    'timestamp_sec': int(row['timestamp_sec']) if row['timestamp_sec'] is not None else None,
                    'created_at': row['created_at'].isoformat() if row['created_at'] else None,
                }
            }), 201
    except Exception as e:
        logger.error(f"Error in create_call_note: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to create call note: {str(e)}'}), 500


@analytics_bp.route('/calls/tags', methods=['POST'])
@token_required
def bulk_call_tags():
    """
    Bulk add/remove tags for multiple calls.
    Body:
      { transcription_ids: number[], tag: string, action: "add"|"remove" }
    """
    try:
        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        body = request.json or {}
        transcription_ids = body.get('transcription_ids') or []
        tag = (body.get('tag') or '').strip()
        action = (body.get('action') or 'add').strip().lower()

        if not isinstance(transcription_ids, list) or not transcription_ids:
            return jsonify({'success': False, 'message': 'transcription_ids must be a non-empty list'}), 400
        if not tag:
            return jsonify({'success': False, 'message': 'tag is required'}), 400
        if action not in ('add', 'remove'):
            return jsonify({'success': False, 'message': 'action must be add or remove'}), 400

        cleaned_ids = []
        for x in transcription_ids:
            try:
                cleaned_ids.append(int(x))
            except Exception:
                continue
        cleaned_ids = list(dict.fromkeys(cleaned_ids))
        if not cleaned_ids:
            return jsonify({'success': False, 'message': 'No valid transcription_ids provided'}), 400

        tag = tag[:50]
        current_user = getattr(request, 'current_user', {}) or {}
        created_by = current_user.get('email') or current_user.get('user', {}).get('name')
        created_by = (created_by or '')[:100] or None

        with tenant_session_scope(tenant_id) as session:
            if action == 'add':
                session.execute(
                    text("""
                        INSERT INTO winaudit.call_tags (transcription_id, tag, created_by)
                        SELECT x, :tag, :created_by
                        FROM unnest(:ids) AS x
                        ON CONFLICT DO NOTHING
                    """),
                    {'ids': cleaned_ids, 'tag': tag, 'created_by': created_by}
                )
            else:
                session.execute(
                    text("""
                        DELETE FROM winaudit.call_tags
                        WHERE tag = :tag AND transcription_id = ANY(:ids)
                    """),
                    {'ids': cleaned_ids, 'tag': tag}
                )
            write_audit_event(
                tenant_id=tenant_id,
                event_type='user_change',
                event_source=f'analytics.tags.{action}',
                event_description=f"{action.title()} tag '{tag}' for {len(cleaned_ids)} transcription(s)",
                created_by=created_by,
                session=session,
            )
            session.commit()

            return jsonify({'success': True, 'message': 'Tags updated'}), 200
    except Exception as e:
        logger.error(f"Error in bulk_call_tags: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to update tags: {str(e)}'}), 500

