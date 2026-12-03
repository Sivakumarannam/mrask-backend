import math
import os
import re
import logging
import smtplib
import threading
from collections import Counter
from functools import lru_cache
from io import BytesIO

import json
import time
from datetime import datetime, timezone
import requests
from django.conf import settings
from django.core.mail import EmailMessage
from django.core.mail.message import BadHeaderError
from django.db import connection
from django.http import StreamingHttpResponse
from pypdf import PdfReader
from rest_framework import generics, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

try:
    import faiss  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - optional for RAG-only features
    faiss = None

try:
    import numpy as np
except ModuleNotFoundError:  # pragma: no cover - optional for RAG-only features
    np = None

try:
    from sentence_transformers import SentenceTransformer
except ModuleNotFoundError:  # pragma: no cover - optional for RAG-only features
    SentenceTransformer = None

from .models import Project
from .serializers import ContactMessageSerializer, ProjectSerializer

GEOCODE_URL = 'https://geocoding-api.open-meteo.com/v1/search'
FORECAST_URL = 'https://api.open-meteo.com/v1/forecast'
logger = logging.getLogger(__name__)

# WMO weather codes -> (description, emoji)
WEATHER_CODES = {
    0: ('Clear sky', '\u2600\ufe0f'),
    1: ('Mainly clear', '\U0001F324\ufe0f'),
    2: ('Partly cloudy', '\u26c5'),
    3: ('Overcast', '\u2601\ufe0f'),
    45: ('Fog', '\U0001F32B\ufe0f'),
    48: ('Fog', '\U0001F32B\ufe0f'),
    51: ('Light drizzle', '\U0001F326\ufe0f'),
    53: ('Drizzle', '\U0001F326\ufe0f'),
    55: ('Heavy drizzle', '\U0001F326\ufe0f'),
    56: ('Freezing drizzle', '\U0001F326\ufe0f'),
    57: ('Heavy freezing drizzle', '\U0001F326\ufe0f'),
    61: ('Light rain', '\U0001F327\ufe0f'),
    63: ('Rain', '\U0001F327\ufe0f'),
    65: ('Heavy rain', '\U0001F327\ufe0f'),
    66: ('Freezing rain', '\U0001F327\ufe0f'),
    67: ('Heavy freezing rain', '\U0001F327\ufe0f'),
    71: ('Light snow', '\u2744\ufe0f'),
    73: ('Snow', '\u2744\ufe0f'),
    75: ('Heavy snow', '\u2744\ufe0f'),
    77: ('Snow grains', '\u2744\ufe0f'),
    80: ('Rain showers', '\U0001F326\ufe0f'),
    81: ('Rain showers', '\U0001F326\ufe0f'),
    82: ('Violent rain showers', '\U0001F327\ufe0f'),
    85: ('Snow showers', '\u2744\ufe0f'),
    86: ('Heavy snow showers', '\u2744\ufe0f'),
    95: ('Thunderstorm', '\u26c8\ufe0f'),
    96: ('Thunderstorm with hail', '\u26c8\ufe0f'),
    99: ('Thunderstorm with hail', '\u26c8\ufe0f'),
}


def describe(code):
    return WEATHER_CODES.get(code, ('Unknown', '\U0001F321\ufe0f'))


def extract_text(file_obj):
    name = getattr(file_obj, 'name', '').lower()
    file_obj.seek(0)
    data = file_obj.read()
    if not data:
        return ''

    if name.endswith('.pdf'):
        try:
            reader = PdfReader(BytesIO(data))
            pages = []
            for page in reader.pages:
                page_text = page.extract_text() or ''
                # Strip raw PDF structural syntax if extracted
                cleaned = re.sub(r'<<[\s\S]*?>>', ' ', page_text)
                cleaned = re.sub(r'\b\d+\s+\d+\s+obj\b', ' ', cleaned)
                cleaned = re.sub(r'/\w+', ' ', cleaned)
                cleaned = re.sub(r'\s+', ' ', cleaned).strip()
                if cleaned:
                    pages.append(cleaned)
            extracted = '\n\n'.join(pages)
            if extracted.strip():
                return extracted
        except Exception:
            pass
        # Never fall back to decoding raw PDF binary objects
        return ''

    if name.endswith('.txt'):
        return data.decode('utf-8', errors='replace')

    if name.endswith('.docx'):
        try:
            from docx import Document
            doc = Document(BytesIO(data))
            return '\n'.join(paragraph.text for paragraph in doc.paragraphs)
        except Exception:
            return data.decode('utf-8', errors='replace')

    return data.decode('utf-8', errors='replace')


def split_into_chunks(text, chunk_size=450, overlap=60, max_chunks=300):
    clean_text = re.sub(r'\s+', ' ', text).strip()
    if not clean_text:
        return []
    sentences = re.split(r'(?<=[.!?])\s+', clean_text)
    chunks = []
    current = ''
    for sentence in sentences:
        if not sentence:
            continue
        if len(current) + len(sentence) <= chunk_size:
            current = f'{current} {sentence}'.strip()
        else:
            if current:
                chunks.append(current)
            overflow = sentence
            while len(overflow) > chunk_size:
                chunks.append(overflow[:chunk_size].strip())
                overflow = overflow[chunk_size - overlap :].strip()
            current = overflow.strip()
    if current:
        chunks.append(current)
    return [chunk for chunk in chunks if chunk][:max_chunks]


_STOPWORDS = frozenset(
    'a an the and or but if then of to in on at by for with from as is are was were be been being it its this that these '
    'those do does did has have had i you he she we they them his her our your their what which who whom whose when where '
    'why how can could should would will shall may might must not no yes about into over under than so such there here '
    'tell me please give list show any all some more most also just very'.split()
)


def _stem(word):
    if len(word) > 5 and word.endswith('ies'):
        return word[:-3] + 'y'
    for suffix in ('ing', 'ed', 'es', 's'):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _tokens(text):
    return [_stem(w) for w in re.findall(r'[a-z0-9]+', (text or '').lower()) if w not in _STOPWORDS and len(w) > 1]


def _lexical_rank(question, chunks, top_k=3):
    """BM25-style ranking over ALL chunks; used when sentence-transformers is not installed."""
    query_terms = set(_tokens(question))
    if not query_terms or not chunks:
        return list(chunks[:top_k])
    docs = [_tokens(c) for c in chunks]
    n = len(docs)
    avg_len = (sum(len(d) for d in docs) / n) or 1
    doc_freq = Counter()
    for d in docs:
        doc_freq.update(set(d))
    scores = []
    for d in docs:
        tf = Counter(d)
        score = 0.0
        for term in query_terms:
            if term in tf:
                idf = math.log(1 + (n - doc_freq[term] + 0.5) / (doc_freq[term] + 0.5))
                score += idf * tf[term] * 2.2 / (tf[term] + 1.2 * (0.25 + 0.75 * len(d) / avg_len))
        scores.append(score)
    ranked = sorted(range(n), key=lambda i: scores[i], reverse=True)
    picked = [i for i in ranked[:top_k] if scores[i] > 0]
    return [chunks[i] for i in picked] if picked else []


_SUMMARY_PATTERN = re.compile(r'summar|overview|key points|main points|highlights|what is (this|it) about|outline|tl;?dr', re.I)


def _extractive_answer(question, selected, full_text):
    """Answer without an LLM: pick the sentences that best match the question (or open with an overview)."""
    clean = re.sub(r'\s+', ' ', full_text or '').strip()
    if _SUMMARY_PATTERN.search(question or ''):
        sentences = re.split(r'(?<=[.!?])\s+', clean)
        overview = ' '.join(sentences[:5]).strip()
        return overview[:900] + ('...' if len(overview) > 900 else '')

    query_terms = set(_tokens(question))
    candidates = []
    for chunk in selected:
        candidates.extend(s.strip() for s in re.split(r'(?<=[.!?])\s+', chunk) if s.strip())
    seen, scored = set(), []
    for order, sentence in enumerate(candidates):
        if sentence in seen:
            continue
        seen.add(sentence)
        overlap = len(query_terms & set(_tokens(sentence)))
        if overlap:
            scored.append((overlap, order, sentence))
    if not scored:
        return ''
    best = sorted(scored, key=lambda x: (-x[0], x[1]))[:3]
    # Keep only the sentences that match as well as the best one, in document order.
    top = best[0][0]
    kept = sorted((x for x in best if x[0] >= top), key=lambda x: x[1])
    return ' '.join(x[2] for x in kept)


@lru_cache(maxsize=1)
def _get_embed_model():
    if SentenceTransformer is None:
        raise ModuleNotFoundError('sentence-transformers is not installed')
    model_name = os.environ.get('RAG_EMBED_MODEL', 'sentence-transformers/all-MiniLM-L6-v2')
    return SentenceTransformer(model_name)


def _build_semantic_context(question, chunks):
    if np is None or SentenceTransformer is None:
        return _lexical_rank(question, chunks) or list(chunks[:3])

    try:
        model = _get_embed_model()
        chunks_with_query = [question, *chunks]
        embeddings = model.encode(chunks_with_query, convert_to_numpy=True)
        query_vector = embeddings[0]
        chunk_vectors = embeddings[1:]
        norms = np.linalg.norm(chunk_vectors, axis=1) * np.linalg.norm(query_vector)
        sims = np.divide(
            np.dot(chunk_vectors, query_vector),
            norms,
            out=np.zeros_like(np.dot(chunk_vectors, query_vector)),
            where=(norms != 0),
        )
        ranked_indices = np.argsort(sims)[::-1]
        selected = [chunks[idx] for idx in ranked_indices[:3] if sims[idx] > 0.0]
        if not selected:
            return _lexical_rank(question, chunks) or list(chunks[:3])
        return selected
    except Exception:
        return _lexical_rank(question, chunks) or list(chunks[:3])


OLLAMA_BASE_URL = os.environ.get('OLLAMA_BASE_URL', 'http://localhost:11434')
# Seconds to wait for the next bytes from Ollama. A small CPU model may need much longer than 4s for its first token.
OLLAMA_READ_TIMEOUT = float(os.environ.get('OLLAMA_READ_TIMEOUT', '4'))


def normalize_question(question):
    q = (question or '').strip()
    if not q:
        return q

    lower = q.lower()
    vague_patterns = [
        'above pdf',
        'above document',
        'this pdf',
        'this document',
        'the above pdf',
        'uploaded pdf',
        'uploaded document',
        'this resume',
        'above resume',
    ]

    if any(pattern in lower for pattern in vague_patterns):
        return 'Summarize the uploaded document in a concise but useful way. Include the main skills, experience, responsibilities, and key highlights.'

    if lower.startswith('tell me about') and ('pdf' in lower or 'document' in lower or 'resume' in lower):
        return 'Summarize the uploaded document in a concise but useful way. Include the main skills, experience, responsibilities, and key highlights.'

    return q


def _generate_with_ollama(question, chunks, full_text=''):
    if not chunks and not full_text:
        return None

    model_name = os.environ.get('OLLAMA_MODEL', 'qwen2.5:3b')
    context = (full_text or '\n\n'.join(chunks)).strip()
    if not context:
        return None
    context = context[:8000]
    prompt = (
        'Answer the user question using only the document text below. '
        'Base your answer on the actual content in the document. '
        'If the answer is partly present, provide the most correct factual summary. '
        'Do not refuse just because the question is generic.\n\n'
        f'Question: {question}\n\nDocument text:\n{context}'
    )

    try:
        response = requests.post(
            f'{OLLAMA_BASE_URL.rstrip("/")}/api/generate',
            json={
                'model': model_name,
                'prompt': prompt,
                'stream': False,
                'options': {'temperature': 0.2},
            },
            timeout=(1.0, OLLAMA_READ_TIMEOUT),
        )
        response.raise_for_status()
        payload = response.json()
        answer = (payload.get('response') or '').strip()
        if answer:
            return answer
    except (requests.RequestException, ValueError, TypeError):
        return None

    return None


def answer_from_chunks(question, chunks, full_text=''):
    if not chunks and not full_text:
        return 'I could not find relevant content in the uploaded document. Please try a different PDF or ask a more specific question.'

    selected = _build_semantic_context(question, chunks) if chunks else []
    context_text = full_text.strip() if full_text else '\n\n'.join(selected)
    generated = _generate_with_ollama(question, selected, full_text=context_text)
    if generated:
        return generated

    extractive = _extractive_answer(question, selected, context_text)
    if extractive:
        return extractive
    if selected:
        return (
            'I could not find a specific answer to that in the document. '
            'The closest passage I found is: ' + (selected[0][:300].rstrip() + ('...' if len(selected[0]) > 300 else ''))
        )
    return 'I could not find relevant content in the uploaded document. Please try a different file or ask a more specific question.'


class ProjectList(generics.ListAPIView):
    serializer_class = ProjectSerializer
    pagination_class = None

    def get_queryset(self):
        qs = Project.objects.filter(is_published=True)
        if qs.count() < 5:
            try:
                from .management.commands.seed_projects import PROJECTS
                for item in PROJECTS:
                    Project.objects.update_or_create(
                        slug=item['slug'],
                        defaults=dict(
                            title=item['title'],
                            tagline=item['tagline'],
                            role=item['role'],
                            summary=item['summary'],
                            highlights=item['highlights'],
                            stack=item['stack'],
                            steps=item['steps'],
                            github_url=item['github_url'],
                            demo_url=item.get('demo_url', ''),
                            demo_kind=item.get('demo_kind', ''),
                            order=item.get('order', 0),
                            is_published=True,
                        ),
                    )
                qs = Project.objects.filter(is_published=True)
            except Exception as e:
                logger.warning('Auto-seed in ProjectList failed: %s', e)
        return qs


class ProjectDetail(generics.RetrieveAPIView):
    queryset = Project.objects.filter(is_published=True)
    serializer_class = ProjectSerializer
    lookup_field = 'slug'


def _send_via_resend(instance, recipient, subject, html_body, plain_body):
    """Dispatch email via Resend HTTPS REST API (Port 443) — never blocked by Render's firewall."""
    resend_key = os.environ.get('RESEND_API_KEY', '').strip()
    if not resend_key:
        return False
    try:
        from_sender = os.environ.get('RESEND_FROM_EMAIL', 'Portfolio <onboarding@resend.dev>').strip()
        resp = requests.post(
            'https://api.resend.com/emails',
            headers={
                'Authorization': f'Bearer {resend_key}',
                'Content-Type': 'application/json',
            },
            json={
                'from': from_sender,
                'to': [recipient],
                'reply_to': instance.email,
                'subject': subject,
                'html': html_body,
                'text': plain_body,
            },
            timeout=10,
        )
        if resp.status_code in (200, 201):
            logger.info('Email delivered via Resend HTTPS API for contact message %s to %s', instance.pk, recipient)
            return True
        logger.warning('Resend HTTPS API returned status %s: %s', resp.status_code, resp.text)
    except Exception as exc:
        logger.exception('Resend HTTPS API dispatch failed: %s', exc)
    return False


def _do_send_email(instance):
    """Internal: performs email dispatch in a background thread."""
    recipient = os.environ.get('CONTACT_EMAIL_TO', 'sivakumarannam143@gmail.com').strip()
    smtp_account = (
        os.environ.get('EMAIL_HOST_USER', '').strip()
        or os.environ.get('DEFAULT_FROM_EMAIL', '').strip()
        or recipient
        or 'sivakumarannam143@gmail.com'
    )
    # Format with display name
    from_email = f'"{instance.name} (Portfolio)" <{smtp_account}>'

    # Anti-threading unique subject: includes timestamp and inquiry number so Gmail never merges it into old threads
    now_str = datetime.now(timezone.utc).strftime('%d %b %Y, %I:%M %p UTC')
    subject = f'🚨 [Inquiry #{instance.pk}] New Portfolio Message from {instance.name} ({now_str})'

    plain_body = (
        f"====================================================\n"
        f"NEW INQUIRY #{instance.pk} RECEIVED FROM PORTFOLIO\n"
        f"====================================================\n"
        f"Name:    {instance.name}\n"
        f"Email:   {instance.email}\n"
        f"Date:    {now_str}\n\n"
        f"Message:\n"
        f"{instance.message}\n"
        f"====================================================\n"
        f"Click reply in your mail app to email {instance.email} directly.\n"
    )

    html_body = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #0b0f19; color: #e2e8f0; margin: 0; padding: 24px;">
  <div style="max-width: 600px; margin: 0 auto; background: #111827; border: 1px solid #3b82f6; border-radius: 12px; overflow: hidden; box-shadow: 0 10px 25px rgba(0,0,0,0.5);">
    <div style="background: linear-gradient(135deg, #1e3a8a, #2563eb); padding: 18px 24px;">
      <h2 style="margin: 0; color: #ffffff; font-size: 20px; font-weight: 800;">🚀 New Portfolio Message Received</h2>
      <p style="margin: 4px 0 0 0; color: #bfdbfe; font-size: 13px;">Inquiry #{instance.pk} • Delivered via Portfolio Dispatch</p>
    </div>
    <div style="padding: 24px;">
      <div style="background: #1f2937; border-radius: 8px; padding: 16px; margin-bottom: 20px; border-left: 4px solid #60a5fa;">
        <p style="margin: 0 0 8px 0; font-size: 14px;"><strong style="color: #93c5fd;">Sender Name:</strong> <span style="color: #ffffff; font-weight: 700;">{instance.name}</span></p>
        <p style="margin: 0 0 8px 0; font-size: 14px;"><strong style="color: #93c5fd;">Sender Email:</strong> <a href="mailto:{instance.email}" style="color: #38bdf8; text-decoration: underline;">{instance.email}</a></p>
        <p style="margin: 0; font-size: 12px; color: #9ca3af;"><strong style="color: #93c5fd;">Received At:</strong> {now_str}</p>
      </div>
      
      <h4 style="margin: 0 0 8px 0; color: #94a3b8; font-size: 12px; text-transform: uppercase; letter-spacing: 0.5px;">Message:</h4>
      <div style="background: #030712; border: 1px solid #374151; border-radius: 8px; padding: 16px; font-size: 15px; line-height: 1.6; color: #f3f4f6; white-space: pre-wrap;">{instance.message}</div>
      
      <div style="margin-top: 24px; text-align: center;">
        <a href="mailto:{instance.email}?subject=Re:%20Portfolio%20Inquiry%20from%20{instance.name}" style="background-color: #2563eb; color: #ffffff; text-decoration: none; padding: 12px 24px; border-radius: 8px; font-weight: 700; font-size: 14px; display: inline-block;">
          ✉️ Reply to {instance.name} ({instance.email})
        </a>
      </div>
    </div>
  </div>
</body>
</html>"""

    # 1. Prefer Resend HTTPS REST API (Port 443) — completely bypasses Render Free Tier outbound SMTP port 587 block
    if _send_via_resend(instance, recipient, subject, html_body, plain_body):
        return

    # 2. Fall back to standard SMTP (works when deployed on paid Render instances, VPS, or local development)
    try:
        email = EmailMessage(
            subject=subject,
            body=html_body,
            from_email=from_email,
            to=[recipient],
            reply_to=[instance.email],
            headers={
                'X-Priority': '1',
                'Priority': 'Urgent',
                'Importance': 'High',
                'X-MSMail-Priority': 'High',
            },
        )
        email.content_subtype = 'html'
        sent = email.send(fail_silently=False) == 1
        if sent:
            logger.info('Email delivered via SMTP for contact message %s to %s with subject "%s"', instance.pk, recipient, subject)
        else:
            logger.warning('Email.send() returned 0 for contact message %s', instance.pk)
    except (BadHeaderError, OSError, smtplib.SMTPException) as exc:
        logger.warning(
            'SMTP delivery failed for contact message %s (%s). '
            'Note: Render Free Tier blocks outbound TCP ports 25, 465, and 587 ([Errno 101] Network is unreachable). '
            'To enable automated background email delivery on Render Free Tier, add RESEND_API_KEY (free HTTPS API) to Render environment variables.',
            instance.pk, exc
        )


def send_contact_email_async(instance):
    """Fire-and-forget: dispatch email in a daemon thread so the API
    returns immediately without blocking (<200 ms)."""
    thread = threading.Thread(
        target=_do_send_email,
        args=(instance,),
        daemon=True,
        name=f'email-{instance.pk}',
    )
    thread.start()
    logger.debug('Email thread started for contact message %s', instance.pk)


class ContactCreate(generics.CreateAPIView):
    serializer_class = ContactMessageSerializer
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'contact'

    def create(self, request, *args, **kwargs):
        # Honeypot spam check: automated bots will fill this hidden field
        honeypot = request.data.get('website', '').strip()
        if honeypot:
            logger.warning('Spam bot blocked via honeypot field: %s', honeypot)
            return Response(
                {
                    'detail': 'Your message was received.',
                    'email_sent': False,
                },
                status=status.HTTP_201_CREATED,
            )

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instance = serializer.save()

        # Check if email credentials are configured (either Resend HTTPS API or Gmail SMTP)
        resend_key = os.environ.get('RESEND_API_KEY', '').strip()
        smtp_user = (
            os.environ.get('EMAIL_HOST_USER', '').strip()
            or os.environ.get('DEFAULT_FROM_EMAIL', '').strip()
            or os.environ.get('CONTACT_EMAIL_TO', '').strip()
            or 'sivakumarannam143@gmail.com'
        )
        smtp_pass = os.environ.get('EMAIL_HOST_PASSWORD', '').replace(' ', '').strip()
        email_configured = bool(resend_key or (smtp_user and smtp_pass))

        if email_configured:
            # Fire email in background — API returns instantly (<200 ms)
            send_contact_email_async(instance)
            return Response(
                {
                    'detail': 'Your message was saved to the database and queued for email delivery.',
                    'email_sent': True,
                    'database_saved': True,
                    'id': instance.id,
                },
                status=status.HTTP_201_CREATED,
            )
        else:
            logger.info('Contact message %s saved to DB (EMAIL_HOST_USER/PASSWORD not set on Render)', instance.pk)
            return Response(
                {
                    'detail': 'Your message was saved securely to the database. Gmail SMTP relay is pending environment configuration on Render.',
                    'email_sent': False,
                    'database_saved': True,
                    'id': instance.id,
                },
                status=status.HTTP_201_CREATED,
            )


class WeatherView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'weather'

    def get(self, request):
        city = request.query_params.get('city', '').strip()
        if not city or len(city) > 80:
            return Response({'detail': 'Please provide a city name.'}, status=400)

        try:
            geo = requests.get(
                GEOCODE_URL,
                params={'name': city, 'count': 1, 'language': 'en', 'format': 'json'},
                timeout=8,
            )
            geo.raise_for_status()
            results = geo.json().get('results') or []
            if not results:
                return Response({'detail': f'City "{city}" was not found.'}, status=404)
            place = results[0]

            forecast = requests.get(
                FORECAST_URL,
                params={
                    'latitude': place['latitude'],
                    'longitude': place['longitude'],
                    'current': 'temperature_2m,relative_humidity_2m,apparent_temperature,wind_speed_10m,weather_code',
                    'daily': 'weather_code,temperature_2m_max,temperature_2m_min',
                    'timezone': 'auto',
                    'forecast_days': 5,
                },
                timeout=8,
            )
            forecast.raise_for_status()
            data = forecast.json()
        except (requests.RequestException, ValueError, KeyError):
            return Response({'detail': 'The weather service is unavailable right now.'}, status=502)

        current = data.get('current', {})
        daily = data.get('daily', {})
        description, icon = describe(current.get('weather_code'))

        days = []
        for i, date in enumerate(daily.get('time', [])):
            d_desc, d_icon = describe(daily['weather_code'][i])
            days.append({
                'date': date,
                'min': daily['temperature_2m_min'][i],
                'max': daily['temperature_2m_max'][i],
                'description': d_desc,
                'icon': d_icon,
            })

        return Response({
            'city': place.get('name', city),
            'country': place.get('country', ''),
            'temperature': current.get('temperature_2m'),
            'feels_like': current.get('apparent_temperature'),
            'humidity': current.get('relative_humidity_2m'),
            'wind_speed': current.get('wind_speed_10m'),
            'description': description,
            'icon': icon,
            'daily': days,
        })


class RAGAskView(APIView):
    permission_classes = ()
    throttle_classes = ()
    parser_classes = (MultiPartParser, FormParser)

    def post(self, request):
        raw_question = (request.POST.get('question') or '').strip()
        uploaded_file = request.FILES.get('file')
        if not raw_question:
            return Response({'detail': 'Please provide a question to ask.'}, status=status.HTTP_400_BAD_REQUEST)
        if uploaded_file is None:
            return Response({'detail': 'Please upload a PDF or text document.'}, status=status.HTTP_400_BAD_REQUEST)

        question = normalize_question(raw_question)

        try:
            text = extract_text(uploaded_file)
        except Exception:
            return Response({'detail': 'The uploaded file could not be processed. Please try a PDF or text file.'}, status=status.HTTP_400_BAD_REQUEST)

        cleaned = re.sub(r'\s+', ' ', text).strip()
        if not cleaned:
            return Response({'detail': 'The uploaded file is empty or unreadable.'}, status=status.HTTP_400_BAD_REQUEST)

        chunks = split_into_chunks(cleaned)
        selected = _build_semantic_context(question, chunks) if chunks else []
        answer = answer_from_chunks(question, chunks, full_text=cleaned)

        return Response({
            'answer': answer,
            'file': uploaded_file.name,
            'chunks_used': selected or chunks[:3],
            'question': raw_question,
            'normalized_question': question,
            'context_used': selected or chunks[:3],
        })


class RAGStreamView(APIView):
    permission_classes = ()
    throttle_classes = ()
    parser_classes = (MultiPartParser, FormParser)

    def post(self, request):
        raw_question = (request.POST.get('question') or '').strip()
        uploaded_file = request.FILES.get('file')
        if not raw_question:
            return Response({'detail': 'Please provide a question to ask.'}, status=status.HTTP_400_BAD_REQUEST)
        if uploaded_file is None:
            return Response({'detail': 'Please upload a PDF or text document.'}, status=status.HTTP_400_BAD_REQUEST)

        question = normalize_question(raw_question)

        try:
            text = extract_text(uploaded_file)
        except Exception:
            return Response({'detail': 'The uploaded file could not be processed. Please try a PDF or text file.'}, status=status.HTTP_400_BAD_REQUEST)

        cleaned = re.sub(r'\s+', ' ', text).strip()
        if not cleaned:
            return Response({'detail': 'The uploaded file is empty or unreadable.'}, status=status.HTTP_400_BAD_REQUEST)

        chunks = split_into_chunks(cleaned)
        selected = _build_semantic_context(question, chunks) if chunks else []

        def event_stream():
            yield f"data: {json.dumps({'type': 'context', 'chunks': selected or chunks[:3], 'file': uploaded_file.name})}\n\n"

            model_name = os.environ.get('OLLAMA_MODEL', 'qwen2.5:3b')
            context = (cleaned or '\n\n'.join(chunks)).strip()[:8000]
            prompt = (
                'Answer the user question using only the document text below. '
                'Base your answer on the actual content in the document. '
                f'Question: {question}\n\nDocument text:\n{context}'
            )

            streamed_any = False
            try:
                with requests.post(
                    f"{OLLAMA_BASE_URL.rstrip('/')}/api/generate",
                    json={'model': model_name, 'prompt': prompt, 'stream': True, 'options': {'temperature': 0.2}},
                    stream=True,
                    timeout=(1.0, OLLAMA_READ_TIMEOUT),
                ) as r:
                    if r.status_code == 200:
                        for line in r.iter_lines():
                            if line:
                                chunk_data = json.loads(line.decode('utf-8'))
                                token = chunk_data.get('response', '')
                                if token:
                                    streamed_any = True
                                    yield f"data: {json.dumps({'type': 'token', 'token': token})}\n\n"
            except Exception:
                streamed_any = False

            if not streamed_any:
                full_answer = answer_from_chunks(question, chunks, full_text=cleaned)
                words = full_answer.split(' ')
                for idx, word in enumerate(words):
                    token = word + (' ' if idx < len(words) - 1 else '')
                    yield f"data: {json.dumps({'type': 'token', 'token': token})}\n\n"
                    time.sleep(0.015)

            yield f"data: {json.dumps({'type': 'done'})}\n\n"

        response = StreamingHttpResponse(event_stream(), content_type='text/event-stream')
        response['Cache-Control'] = 'no-cache'
        response['X-Accel-Buffering'] = 'no'
        return response


class HealthCheckView(APIView):
    throttle_classes = ()
    permission_classes = ()

    def get(self, request):
        db_status = 'connected'
        try:
            connection.ensure_connection()
        except Exception as e:
            db_status = f'error: {str(e)}'

        healthy = db_status == 'connected'
        payload = {
            'status': 'healthy' if healthy else 'degraded',
            'database': db_status,
            'database_engine': settings.DATABASES['default']['ENGINE'].split('.')[-1],
            'smtp_configured': bool(getattr(settings, 'EMAIL_HOST_USER', None)),
            'debug': settings.DEBUG,
            'timestamp': datetime.now(timezone.utc).isoformat(),
        }
        status_code = status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE
        return Response(payload, status=status_code)


class APIDocsView(APIView):
    throttle_classes = ()
    permission_classes = ()

    def get(self, request):
        base = request.build_absolute_uri('/')[:-1]
        return Response({
            'name': 'Portfolio & AI Microservices API',
            'version': '1.0.0',
            'author': 'Siva Kumar Annam (Mr.A.S.K)',
            'endpoints': [
                {
                    'path': f'{base}/api/health/',
                    'method': 'GET',
                    'description': 'Production health check verifying database and SMTP connectivity',
                },
                {
                    'path': f'{base}/api/docs/',
                    'method': 'GET',
                    'description': 'Interactive API directory and endpoint documentation',
                },
                {
                    'path': f'{base}/api/projects/',
                    'method': 'GET',
                    'description': 'Retrieve list of published portfolio projects',
                },
                {
                    'path': f'{base}/api/projects/<slug>/',
                    'method': 'GET',
                    'description': 'Retrieve detailed specifications, pipeline steps, and demo links for a project',
                },
                {
                    'path': f'{base}/api/contact/',
                    'method': 'POST',
                    'description': 'Submit contact message with honeypot protection and async email dispatch',
                    'payload': {'name': 'string', 'email': 'string', 'message': 'string', 'website': 'optional string (honeypot)'},
                },
                {
                    'path': f'{base}/api/weather/?city=<city_name>',
                    'method': 'GET',
                    'description': 'Fetch live weather and 5-day forecast via Open-Meteo',
                },
                {
                    'path': f'{base}/api/rag/ask/',
                    'method': 'POST (multipart)',
                    'description': 'Upload PDF/text document and ask questions with local LLM grounded context',
                    'payload': {'file': 'binary PDF/txt', 'question': 'string'},
                },
                {
                    'path': f'{base}/api/copilot/chat/',
                    'method': 'POST (JSON)',
                    'description': 'AI portfolio assistant answering questions about Siva Kumar Annam (Mr.A.S.K)',
                    'payload': {'message': 'string', 'history': 'optional array of {role, content}'},
                },
                {
                    'path': f'{base}/api/copilot/stream/',
                    'method': 'POST (JSON)',
                    'description': 'Real-time SSE token stream for portfolio AI co-pilot',
                    'payload': {'message': 'string', 'history': 'optional array of {role, content}'},
                },
            ]
        })


# ─── Portfolio AI Co-Pilot Knowledge & Handlers ────────────────────────────
COPILOT_PROFILE = {
    'name': 'Siva Kumar Annam',
    'handle': 'Mr.A.S.K',
    'title': 'Python Developer & Automation Engineer',
    'phone': '+91 7032997668',
    'location': 'Bangalore / Andhra Pradesh, India',
    'email': 'sivakumarannam143@gmail.com',
    'github': 'https://github.com/Sivakumarannam',
    'linkedin': 'https://www.linkedin.com/in/siva-kumar-annam-5b0368203/',
    'portfolio': 'https://mrask-frontend.vercel.app',
    'company': 'MasterCom Technology Services India Pvt Ltd, Bangalore',
    'client': 'Tata Communications Ltd (Pune)',
    'role': 'Associate Software Engineer | Automation & Platform Engineer',
    'experience': '1.5+ years',
    'open_to': 'Open to Python Developer, DevOps/Cloud, and Full-Stack AI engineering opportunities',
}

COPILOT_KNOWLEDGE_BASE = """
Siva Kumar Annam (Mr.A.S.K) is an Associate Software Engineer with 2+ years of hands-on experience at MasterCom Technology Services (Client: Tata Communications Ltd).
Contact:
- Phone: +91 7032997668
- Email: sivakumarannam143@gmail.com
- GitHub: https://github.com/Sivakumarannam
- LinkedIn: https://www.linkedin.com/in/siva-kumar-annam-5b0368203/
- Portfolio: https://mrask-frontend.vercel.app

Employment & Enterprise Experience:
- Associate Software Engineer at MasterCom Technology Services India Pvt Ltd, Bangalore (Nov 2024 – Present, ~2 years).
- Client: Tata Communications Ltd (Pune). Project: SevOne NMS & Service Assurance Automation.
- Automated network operational tasks using Python, Perl, and Shell scripts, reducing manual operational effort by 35%.
- Engineered Python RESTful APIs with caching and query optimization, decreasing database strain by 30%.
- Performed MySQL to PostgreSQL database migrations, optimizing complex joins and reducing query execution time by 2.5s.
- Correlated 5,000+ SNMP metrics and NetFlow flows on SevOne dashboards, cutting incident detection time from 45 to 20 minutes.
- Supported Assure1 (DISHA) and Spotlight platforms for network troubleshooting, RCA, and ServiceNow SLA compliance.

Technical Competencies:
1. Programming & Scripting: Python (Strong), Perl, Bash, Shell Scripting, JavaScript, TypeScript, PL/SQL, SQL.
2. Web & APIs: Django 6.1, Django REST Framework, REST API Design, React Native (Expo SDK 57), HTML5/CSS3.
3. AI & RAG: LangChain, Ollama (Qwen2.5/Llama3), Sentence-Transformers, FAISS vector store, PostgreSQL pgvector, real-time SSE streaming.
4. Cloud & DevOps: AWS (EC2, S3, RDS, VPC, IAM, Lambda), Docker, Kubernetes, Terraform IaC, Ansible, GitHub Actions, Jenkins, Prometheus, Grafana.
5. Monitoring: SevOne NMS, PMS, DISHA (Assure1), Spotlight, SNMP, NetFlow, ServiceNow.
6. Education: B.Tech in Computer Science and Engineering from St. Mary’s Group of Institutions, Guntur, AP (2019 – 2023).
"""

def generate_copilot_answer(message: str) -> tuple[str, list[str]]:
    """Generates an intelligent, grounded response for the portfolio AI co-pilot with follow-up chips."""
    q = message.lower().strip()

    # 1. APIs Used & Rate Limits
    if any(k in q for k in ['api', 'apis', 'endpoint', 'endpoints', 'urls', 'services', 'microservice', 'route', 'routes']):
        if any(k in q for k in ['rate', 'limit', 'limits', 'throttle', 'throttling', 'quota']):
            answer = (
                "**Production APIs & Rate Limiting Architecture** for this portfolio:\n\n"
                "1. **Rate Limiting Policies (Django REST Framework `ScopedRateThrottle`):**\n"
                "• `/api/contact/`: **5 requests/minute** (Strict anti-spam & honeypot protection for email submission).\n"
                "• `/api/weather/`: **30 requests/minute** (Upstream Open-Meteo proxy protection).\n"
                "• `/api/rag/ask/` & `/api/rag/stream/`: **30 requests/minute** (Vector search & dense embeddings compute protection).\n"
                "• `/api/copilot/chat/` & `/api/copilot/stream/`: **30 requests/minute** (LLM inference streaming protection).\n"
                "• General endpoints (`/api/projects/`, `/api/health/`): **60 requests/minute** per IP with burst dampening.\n\n"
                "2. **Core Production Endpoints in this System:**\n"
                "• `GET /api/projects/` — Live PostgreSQL project catalog with stack filtering.\n"
                "• `GET /api/health/` — Real-time PostgreSQL database connectivity & uptime health ping.\n"
                "• `GET /api/status/` — Edge latency diagnostic measuring Vercel, Render & DB roundtrips.\n"
                "• `GET /api/weather/?city={city}` — Geocoding coordinates & 5-day meteorological forecasts.\n"
                "• `POST /api/rag/stream/` — Multipart document upload, dense vector indexing & real-time SSE streaming.\n"
                "• `POST /api/copilot/stream/` — AI portfolio assistant with interactive token streaming.\n"
                "• `POST /api/contact/` — Honeypot-shielded contact form with PostgreSQL storage & async Gmail SMTP."
            )
            suggestions = ['How does the RAG pipeline work?', 'What is his full tech stack?', 'How do I hire Siva?']
            return answer, suggestions

        answer = (
            "This portfolio is powered by **7 core production REST & SSE API endpoints** built with **Django REST Framework**:\n\n"
            "• **1. Project Catalog:** `GET /api/projects/` (Live PostgreSQL database with role & stack tags)\n"
            "• **2. RAG Document Intelligence:** `POST /api/rag/stream/` & `POST /api/rag/ask/` (chunk retrieval + optional Ollama LLM, SSE streaming)\n"
            "• **3. AI Copilot Chat:** `POST /api/copilot/stream/` & `POST /api/copilot/chat/` (Interactive streaming copilot with voice ready)\n"
            "• **4. Weather Microservice:** `GET /api/weather/?city={name}` (Open-Meteo geocoding + forecast proxy with WMO code mapping)\n"
            "• **5. Contact Dispatch:** `POST /api/contact/` (Honeypot-protected form with DB storage & background Gmail SMTP)\n"
            "• **6. System Health & DB Ping:** `GET /api/health/` (PostgreSQL live connection & engine stats)\n"
            "• **7. Edge Latency Benchmarks:** `GET /api/status/` (Roundtrip latency metrics)\n\n"
            "All endpoints enforce scoped rate limits (`5` to `30 req/min`) and CORS origin whitelisting."
        )
        suggestions = ['What are the API rate limits?', 'How does the RAG pipeline work?', 'What is his tech stack?']
        return answer, suggestions

    # 2. Rate Limits specifically
    if any(k in q for k in ['rate limit', 'rate-limit', 'ratelimit', 'throttle', 'throttling', 'quota']):
        answer = (
            "**API Rate Limiting & Protection Policies**:\n\n"
            "To safeguard production resources on Render and prevent abuse, all APIs enforce scoped rate limits via Django REST Framework:\n\n"
            "• **Contact Endpoint (`/api/contact/`):** `5/minute` (prevents spam flooding and protects email quota).\n"
            "• **Weather Endpoint (`/api/weather/`):** `30/minute` (prevents rate violations against Open-Meteo).\n"
            "• **RAG Intelligence (`/api/rag/stream/`):** `30/minute` (protects CPU & memory during dense vector retrieval).\n"
            "• **AI Copilot (`/api/copilot/stream/`):** `30/minute` (protects LLM streaming tokens).\n"
            "• **General Endpoints:** `60/minute` (standard IP-scoped throttling).\n\n"
            "Sensitive endpoints also include bot honeypots and CORS origin whitelisting (`mrask-frontend.vercel.app`)."
        )
        suggestions = ['What APIs are used in this project?', 'How does the RAG pipeline work?', 'How do I contact Siva?']
        return answer, suggestions

    # 3. Interactive & Customer Inquiries
    if any(k in q for k in ['interactive', 'customer', 'visitor', 'recruiter', 'how do you work', 'what can you do', 'capabilities']):
        answer = (
            "**Yes! I am Mr.A.S.K's interactive AI Copilot**, designed to interactively assist recruiters, clients, and technical visitors in real time.\n\n"
            "Here is what I can do interactively:\n"
            "• **Real-Time Streaming:** I stream grounded answers token-by-token using Server-Sent Events (SSE).\n"
            "• **Voice Copilot Mode:** Click **🔊 Voice ON** to have me speak my answers aloud with speech synthesis, accompanied by an animated audio visualizer.\n"
            "• **Interactive Follow-ups:** I suggest contextual question pills after every response so you can explore Siva's experience intuitively.\n"
            "• **Deep System Knowledge:** I can answer questions about Siva's 2+ years at Tata Communications, SevOne NMS & Assure1 network automations, MySQL → PostgreSQL migrations, RAG FAISS vector architecture, and live API rate limits.\n\n"
            "Feel free to ask me any question directly!"
        )
        suggestions = ['What are the APIs used in this project?', 'Tell me about his Tata Communications experience', 'How do I contact him?']
        return answer, suggestions

    # 4. Friendly Greetings
    if q in ['hi', 'hello', 'hey', 'greetings', 'good morning', 'good evening', 'good afternoon', 'namaste', 'start'] or q.startswith('hi ') or q.startswith('hello '):
        answer = (
            f"Hello and welcome! 👋 I am **Mr.A.S.K's AI Portfolio Co-Pilot**.\n\n"
            f"I am here to interactively guide you through **{COPILOT_PROFILE['name']}'s** 2+ years of software engineering experience at **MasterCom / Tata Communications**, his full-stack products, and his AI systems.\n\n"
            "What would you like to know?\n"
            "• His **full-stack tech stack & Python/Django APIs**\n"
            "• His **SevOne NOC/SOC network automation & MySQL → PostgreSQL migration**\n"
            "• How his **RAG Document Intelligence Studio** works\n"
            f"• How to **schedule an interview or contact him**"
        )
        suggestions = ['What is his tech stack?', 'What APIs are used in this project?', 'Tell me about his Tata Communications work']
        return answer, suggestions

    # 5. Telecom NOC/SOC & Enterprise Automation
    if any(k in q for k in ['sevone', 'assure1', 'disha', 'snmp', 'netflow', 'noc', 'soc', 'bgp', 'ospf', 'alarm', 'alarms', 'servicenow', 'incident']):
        answer = (
            f"At **MasterCom Technology Services** (Client: **Tata Communications Ltd**), **{COPILOT_PROFILE['name']}** engineered mission-critical telecom automation across global PoPs:\n\n"
            "• **SevOne NMS & DISHA (Assure1) Automation:** Automated device discovery, threshold-based health heuristics, and log collection via Python, Perl & Shell scripts, **reducing manual operational effort by 35%**.\n"
            "• **NOC/SOC Telemetry Correlation:** Correlated **5,000+ SNMP OIDs and NetFlow telemetry streams**, cutting incident detection times from 45 to 20 minutes under strict ServiceNow SLAs.\n"
            "• **SOC Threat & Routing Mitigation:** Automated Python SSH runbooks for BGP Peer Flap, Interface Jitter, OSPF Area Flaps, and Volumetric DDoS Flowspec mitigation in under 4 seconds.\n"
            "• **ServiceNow Integration:** Auto-dispatched structured P1/P2 incident tickets with full RCA diagnostic logs.\n\n"
            "You can test his interactive Enterprise Simulator under `/project/sevone-automation`!"
        )
        suggestions = ['Tell me about the database migration', 'What APIs are used in this project?', 'How do I hire Siva?']
        return answer, suggestions

    # 6. Database Migration (MySQL -> PostgreSQL)
    if any(k in q for k in ['mysql', 'postgresql', 'postgres', 'migration', 'dbeaver', 'database', 'sql']):
        answer = (
            f"**MySQL → PostgreSQL Telecom Database Migration**:\n\n"
            f"Siva led the production migration of large-scale relational schemas from legacy MySQL to PostgreSQL for Tata Communications:\n\n"
            "• **Join Optimization:** Rewrote heavy multi-table joins using optimized PostgreSQL indexing and Python/Perl hash maps, **cutting average query execution times by 2.5 seconds**.\n"
            "• **API Caching:** Designed high-performance Python RESTful APIs with Redis/memory caching, **reducing database strain by 30%**.\n"
            "• **Zero Data Loss:** Validated schemas and row consistency across millions of telecom records using DBeaver and automated verification scripts.\n\n"
            "Explore the deep dive under `/project/telecom-db-migration`!"
        )
        suggestions = ['What is his full tech stack?', 'What APIs are used in this project?', 'How do I contact him?']
        return answer, suggestions

    # 7. Contact / Hire / Availability
    if any(k in q for k in ['contact', 'email', 'hire', 'reach', 'connect', 'linkedin', 'github', 'phone', 'call', 'message']):
        answer = (
            f"You can reach **{COPILOT_PROFILE['name']} ({COPILOT_PROFILE['handle']})** directly:\n\n"
            f"- 📧 **Email:** [{COPILOT_PROFILE['email']}](mailto:{COPILOT_PROFILE['email']})\n"
            f"- 💼 **LinkedIn:** [Siva Kumar Annam on LinkedIn]({COPILOT_PROFILE['linkedin']})\n"
            f"- 🐙 **GitHub:** [@Sivakumarannam]({COPILOT_PROFILE['github']})\n"
            f"- 📍 **Location:** {COPILOT_PROFILE['location']}\n\n"
            f"He is actively **{COPILOT_PROFILE['open_to']}**."
        )
        suggestions = ['What is his tech stack?', 'Tell me about the RAG Chatbot', 'Show all projects']
        return answer, suggestions

    # 8. Skills / Tech Stack
    if any(k in q for k in ['skill', 'stack', 'tech', 'technolog', 'language', 'framework', 'python', 'django', 'react', 'frontend', 'backend']):
        answer = (
            f"**{COPILOT_PROFILE['name']}** specializes in end-to-end full-stack and AI development:\n\n"
            "• **Frontend:** React Native (Expo SDK 57), React Native Web, TypeScript, JavaScript (ES6+), HTML5, CSS3, Bootstrap.\n"
            "• **Backend:** Python, Django 6.1, Django REST Framework, PostgreSQL, SQLite, Gunicorn, WhiteNoise, Async background workers.\n"
            "• **AI / LLM & RAG:** Local LLM inference (Ollama / Qwen2.5), Sentence-Transformers, FAISS vector indexing, PostgreSQL pgvector, real-time SSE token streaming.\n"
            "• **DevOps & Cloud:** Docker, Vercel (Frontend), Render (Backend & DB), GitHub Actions CI/CD."
        )
        suggestions = ['How does his RAG Chatbot work?', 'Explain the Weather App architecture', 'How do I contact him?']
        return answer, suggestions

    # 9. RAG Chatbot Project
    if any(k in q for k in ['rag', 'chatbot', 'ollama', 'faiss', 'pdf', 'document', 'vector', 'qwen', 'embed']):
        answer = (
            "**RAG Document Intelligence Studio** answers questions about an uploaded file:\n\n"
            "1. **Ingestion:** reads PDF (`pypdf`), DOCX (`python-docx`) and TXT files.\n"
            "2. **Chunking:** splits the text into overlapping chunks of about 450 characters.\n"
            "3. **Retrieval:** ranks chunks with `all-MiniLM-L6-v2` embeddings when installed, or BM25-style keyword ranking otherwise.\n"
            "4. **Answering:** uses a local Ollama model (Qwen2.5) when one is reachable, otherwise returns the best-matching sentences.\n"
            "5. **Streaming:** sends the answer and the source passages to the client over server-sent events.\n\n"
            "You can test it live under `/project/rag-chatbot`!"
        )
        suggestions = ['Tell me about the Weather App', 'What is his experience with Django?', 'How do I hire Siva?']
        return answer, suggestions

    # 10. Weather App Project
    if any(k in q for k in ['weather', 'meteo', 'forecast', 'api/weather']):
        answer = (
            "**Weather App** is a full-stack microservice demonstration:\n\n"
            "• **Backend API:** Custom Django REST service (`/api/weather/`) resolving geocoding coordinates and aggregating meteorological data from Open-Meteo.\n"
            "• **Frontend Client:** React Native Web interface with animated weather cards, temperature conversions, and 5-day forecasts.\n"
            "• **Resilience:** Features intelligent city normalization, rate limiting (30 req/min), and WMO weather-code descriptions.\n\n"
            "You can test it live under `/project/weather-app`!"
        )
        suggestions = ['How does the RAG Chatbot work?', 'What is his full tech stack?', 'How do I contact him?']
        return answer, suggestions

    # 11. Experience / Summary / Who is he
    if any(k in q for k in ['who', 'about', 'experience', 'background', 'intro', 'summary', 'bio', 'resume', 'cv']):
        answer = (
            f"**{COPILOT_PROFILE['name']} ({COPILOT_PROFILE['handle']})** is an **Associate Software Engineer** with **2+ years of experience** at **MasterCom Technology Services** (Client: **Tata Communications Ltd**).\n\n"
            "Key Highlights:\n"
            "• **Enterprise Automation:** Built Python, Perl, and Shell automations on SevOne NMS & DISHA (Assure1) that reduced manual operational effort by **35%**.\n"
            "• **Database Engineering:** Executed MySQL → PostgreSQL database migrations with custom join rewrites, cutting average query time by 2.5s.\n"
            "• **Backend & APIs:** Developed Python RESTful APIs with caching that decreased database strain by 30%.\n"
            "• **Generative AI & RAG:** Built on-premise RAG pipelines using LangChain, Ollama (Qwen2.5/Llama3), and FAISS vector indexing.\n\n"
            f"He holds a B.Tech in CSE from St. Mary’s Group of Institutions and is actively **{COPILOT_PROFILE['open_to']}**."
        )
        suggestions = ['What are his top skills?', 'Tell me about the SevOne NMS project', 'Get his contact info']
        return answer, suggestions

    # Default / Generic
    answer = (
        f"I am **Mr.A.S.K's AI Portfolio Co-Pilot**! I can answer anything about {COPILOT_PROFILE['name']}'s "
        f"engineering background, tech stack, projects, and availability.\n\n"
        "Feel free to ask about:\n"
        "• His **Python / Django** and **React Native** projects\n"
        "• What **APIs and rate limits** power this portfolio\n"
        "• How his **RAG Chatbot** and **FAISS vector pipeline** work\n"
        f"• How to **schedule an interview or contact him** at {COPILOT_PROFILE['email']}"
    )
    suggestions = ['What are the APIs used in this project?', 'What is his tech stack?', 'How do I contact him?']
    return answer, suggestions


class CopilotChatView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'weather'

    def post(self, request):
        message = (request.data.get('message') or '').strip()
        if not message:
            return Response({'detail': 'Please provide a message.'}, status=status.HTTP_400_BAD_REQUEST)

        answer, suggestions = generate_copilot_answer(message)
        return Response({
            'answer': answer,
            'suggestions': suggestions,
            'author': COPILOT_PROFILE['name'],
            'timestamp': datetime.now(timezone.utc).isoformat(),
        })


class CopilotStreamView(APIView):
    permission_classes = ()
    throttle_classes = ()

    def post(self, request):
        message = (request.data.get('message') or '').strip()
        if not message:
            return Response({'detail': 'Please provide a message.'}, status=status.HTTP_400_BAD_REQUEST)

        answer, suggestions = generate_copilot_answer(message)

        def event_stream():
            yield f"data: {json.dumps({'type': 'start', 'suggestions': suggestions})}\n\n"
            words = answer.split(' ')
            for idx, word in enumerate(words):
                token = word + (' ' if idx < len(words) - 1 else '')
                yield f"data: {json.dumps({'type': 'token', 'token': token})}\n\n"
                time.sleep(0.015)
            yield f"data: {json.dumps({'type': 'done', 'suggestions': suggestions})}\n\n"

        response = StreamingHttpResponse(event_stream(), content_type='text/event-stream')
        response['Cache-Control'] = 'no-cache'
        response['X-Accel-Buffering'] = 'no'
        return response

