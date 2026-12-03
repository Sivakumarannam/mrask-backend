from django.core.management.base import BaseCommand

from portfolio.models import Project

PROJECTS = [
    {
        'slug': 'sevone-automation',
        'title': 'SevOne NMS, NOC/SOC & Service Assurance Automation',
        'tagline': 'Enterprise NOC/SOC telemetry, security anomaly mitigation & operational automation',
        'role': 'Associate Software Engineer (MasterCom / Client: Tata Communications Ltd)',
        'summary': (
            'End-to-end automation of monitoring, reporting, and operational security tasks across telecom NOC & SOC environments '
            'on SevOne NMS, PMS, and DISHA (Assure1) for Tata Communications Ltd. Built Python and Perl automations that reduced manual '
            'operational effort by 35%, deployed DDoS mitigation runbooks, correlated 5,000+ SNMP & NetFlow streams, and maintained '
            'strict ServiceNow SLAs.'
        ),
        'highlights': [
            'Automated NOC/SOC device discovery, backups, log cleanup, and security telemetry collection via Python, Perl & Shell scripts (cut effort by ~35%)',
            'Correlated 5,000+ SNMP metrics and NetFlow flows on SevOne & Assure1 dashboards, reducing incident detection time from 45 to 20 minutes',
            'Engineered automated Python SSH runbooks mitigating volumetric traffic spikes and routing anomalies in under 4 seconds',
            'Led database migration from MySQL to PostgreSQL with join rewrites via Python/Perl and DBeaver, optimizing query execution by 2.5 seconds',
            'Engineered Python RESTful APIs with caching and performance optimization, reducing database strain by 30%',
            'Delivered L2/L3 support on Assure1 & Spotlight for real-time monitoring, security anomaly troubleshooting, and RCA under strict SLAs in ServiceNow',
        ],
        'stack': ['Python', 'Perl', 'Bash', 'Django REST Framework', 'MySQL', 'PostgreSQL', 'SevOne NMS', 'DISHA (Assure1)', 'NOC/SOC', 'SNMP', 'NetFlow', 'Linux', 'ServiceNow'],
        'steps': [
            'Ingest SNMP & NetFlow telemetry across global PoPs',
            'Correlate 5,000+ metrics & volumetric security anomalies in SevOne/Assure1',
            'Trigger threshold alerts & SOC incident events',
            'Automated Python/Perl scripts execute discovery, diagnostic checks & cleanup',
            'Python REST API serves live NOC/SOC analytics dashboards',
            'Sync tickets & SLA tracking via ServiceNow with RCA logs',
        ],
        'github_url': '',
        'demo_url': '',
        'demo_kind': '',
        'order': 1,
    },
    {
        'slug': 'telecom-db-migration',
        'title': 'MySQL → PostgreSQL Telecom Database Migration',
        'tagline': 'High-throughput database migration, join optimization & Python API caching',
        'role': 'Associate Software Engineer (MasterCom / Client: Tata Communications Ltd)',
        'summary': (
            'Engineered and executed mission-critical database migration from legacy MySQL to PostgreSQL for Tata Communications telecom infrastructure. '
            'Rewrote complex joins using Python and Perl hashes, optimized query execution times by 2.5 seconds, and designed Python RESTful APIs '
            'with caching that cut database strain by 30%.'
        ),
        'highlights': [
            'Successfully migrated large-scale relational schemas from MySQL to PostgreSQL with zero downtime or data loss',
            'Optimized multi-table join logic and query structures, cutting average query execution time by 2.5s',
            'Engineered Python RESTful APIs with caching and parameter validation, reducing database load by 30%',
            'Authored automated Python and Perl validation scripts verifying data integrity across all migrated tables',
        ],
        'stack': ['Python', 'Perl', 'PostgreSQL', 'MySQL', 'SQL', 'DBeaver', 'Linux'],
        'steps': [
            'Schema analysis & data type mapping',
            'Python/Perl automated extraction scripts',
            'PostgreSQL schema creation & indexing',
            'Complex join rewrites & benchmark testing',
            'API caching layer implementation',
            'Cutover validation & SLA signoff',
        ],
        'github_url': '',
        'demo_url': '',
        'demo_kind': '',
        'order': 2,
    },
    {
        'slug': 'rag-chatbot',
        'title': 'RAG Document Intelligence Studio',
        'tagline': 'Upload a PDF, DOCX or TXT file, ask a question, and get an answer with the passages it came from',
        'role': 'Generative AI & LLM Project',
        'summary': (
            'A document question-answering service. You upload a PDF, DOCX or TXT file and ask a question; a Django REST backend '
            'reads the file, splits it into overlapping chunks, ranks them against the question (embedding similarity when '
            'sentence-transformers is installed, keyword ranking otherwise) and answers with a local LLM through Ollama (Qwen2.5) '
            'when one is available, or with the best-matching sentences when it is not. The answer streams to the client over '
            'server-sent events next to the source passages.'
        ),
        'highlights': [
            'Reads PDF (pypdf), DOCX (python-docx) and TXT uploads, up to 10 MB',
            'Splits the text into overlapping chunks of about 450 characters and searches the whole document, not just the start',
            'Two retrieval modes: MiniLM embeddings with cosine similarity (optional) or BM25-style keyword ranking (default)',
            'Optional local LLM through Ollama (qwen2.5:3b, temperature 0.2) with a prompt that restricts answers to the document text',
            'Works without a model too: when Ollama is not reachable it returns the best-matching sentences, so the demo never dead-ends',
            'Streams the answer over server-sent events and shows the matched passages for each question',
        ],
        'stack': ['Python', 'Django', 'Django REST Framework', 'pypdf', 'python-docx', 'Ollama (optional)', 'Qwen2.5 (optional)', 'Sentence-Transformers (optional)', 'React Native'],
        'steps': [
            'Upload a file and ask a question',
            'Extract text from the PDF, DOCX or TXT file',
            'Split into overlapping chunks across the whole document',
            'Rank chunks against the question and keep the top 3 passages',
            'Answer with a local LLM (Ollama) or with the best-matching sentences',
            'Stream the answer and show the source passages',
        ],
        'github_url': 'https://github.com/Sivakumarannam/rag-chatbot-langchain-ollama',
        'demo_url': '',
        'demo_kind': 'rag',
        'order': 3,
    },
    {
        'slug': 'weather-app',
        'title': 'Real-Time Weather Microservice',
        'tagline': 'Geocoding resolver & meteorological forecast microservice',
        'role': 'Full-Stack Microservice',
        'summary': (
            'A small Django REST service that turns a city name into current conditions and a 5-day forecast. '
            "It calls Open-Meteo's free Geocoding and Forecast APIs (no API key needed), converts WMO weather codes into "
            'plain-language conditions, rate-limits each client, and is consumed by a cross-platform Expo client.'
        ),
        'highlights': [
            'Returns current temperature, feels-like, humidity, wind speed and a 5-day min/max forecast for a city name',
            'Two upstream calls per request: Open-Meteo Geocoding (city to latitude/longitude), then Open-Meteo Forecast',
            'Maps WMO weather codes to readable descriptions and icons, so clients never deal with raw codes',
            'Scoped throttling (30 requests/min per client) plus clear 400 / 404 / 502 errors and 8-second upstream timeouts',
            'Expo / React Native client for web, Android and iOS',
        ],
        'stack': ['Python', 'Django', 'Django REST Framework', 'REST API', 'Open-Meteo', 'React Native', 'Expo'],
        'steps': [
            'Client sends a city name to /api/weather/',
            'Django checks the rate limit (30 requests/min)',
            'Open-Meteo Geocoding resolves the city to latitude and longitude',
            'Open-Meteo Forecast returns current conditions and 5 daily forecasts',
            'Backend maps WMO codes to descriptions and icons',
            'Client renders the current weather and the 5-day forecast',
        ],
        'github_url': 'https://github.com/Sivakumarannam/weather_API_Backup',
        'demo_url': '',
        'demo_kind': 'weather',
        'order': 4,
    },
    {
        'slug': 'gitops-platform',
        'title': 'GitOps Continuous Deployment Platform',
        'tagline': 'Automated declarative delivery using GitHub Actions & Kubernetes',
        'role': 'Cloud & DevOps Capstone',
        'summary': (
            'An end-to-end GitOps deployment pipeline utilizing GitHub Actions, Docker containerization, and Kubernetes manifests '
            'for declarative continuous delivery. Automates pipeline execution, container image builds, SonarQube code scanning, '
            'and environment promotion.'
        ),
        'highlights': [
            'Configured automated CI/CD workflows using GitHub Actions and Jenkins with Slack notifications',
            'Integrated SonarQube for static code quality analysis and Nexus for artifact management',
            'Managed Kubernetes deployments, services, ConfigMaps, Secrets, and resource limits',
            'Implemented Infrastructure as Code (IaC) patterns using Terraform for repeatable cloud provisioning',
        ],
        'stack': ['Docker', 'Kubernetes', 'GitHub Actions', 'Jenkins', 'Terraform', 'AWS', 'SonarQube', 'Linux'],
        'steps': [
            'Code push triggers GitHub Actions workflow',
            'Linting & unit tests run in parallel runner',
            'SonarQube validates code quality & security',
            'Docker container image built and tagged',
            'Pushed to container registry',
            'Kubernetes applies declarative manifest updates',
        ],
        'github_url': '',
        'demo_url': '',
        'demo_kind': '',
        'order': 5,
    },
]


class Command(BaseCommand):
    help = 'Create or update the portfolio projects.'

    def handle(self, *args, **options):
        for data in PROJECTS:
            slug = data['slug']
            _, created = Project.objects.update_or_create(slug=slug, defaults=data)
            self.stdout.write(f"{'Created' if created else 'Updated'}: {slug}")
