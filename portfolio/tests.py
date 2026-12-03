from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from .models import ContactMessage, Project


class PortfolioAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.project = Project.objects.create(
            slug='test-project',
            title='Test Project',
            tagline='A test project',
            role='Solo',
            summary='Testing summary',
            highlights=['Point 1', 'Point 2'],
            stack=['Python', 'Django'],
            steps=['Step 1', 'Step 2'],
            github_url='https://github.com/example/test',
            demo_url='',
            demo_kind='',
            is_published=True,
            order=1,
        )

    def test_project_list(self):
        response = self.client.get('/api/projects/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(isinstance(data, list))
        self.assertGreaterEqual(len(data), 1)
        self.assertEqual(data[0]['slug'], 'test-project')

    def test_project_detail(self):
        response = self.client.get('/api/projects/test-project/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['title'], 'Test Project')

    def test_project_detail_not_found(self):
        response = self.client.get('/api/projects/non-existent-project/')
        self.assertEqual(response.status_code, 404)

    def test_weather_endpoint_maps_open_meteo_response(self):
        from unittest import mock

        def fake_get(url, params=None, timeout=None):
            resp = mock.Mock()
            resp.raise_for_status = lambda: None
            if 'geocoding' in url:
                resp.json.return_value = {'results': [{'name': 'Guntur', 'country': 'India', 'latitude': 16.3, 'longitude': 80.4}]}
            else:
                resp.json.return_value = {
                    'current': {'temperature_2m': 25.0, 'apparent_temperature': 29.0, 'relative_humidity_2m': 80, 'wind_speed_10m': 4.0, 'weather_code': 66},
                    'daily': {'time': ['2026-01-01'], 'weather_code': [85], 'temperature_2m_min': [20.0], 'temperature_2m_max': [30.0]},
                }
            return resp

        with mock.patch('portfolio.views.requests.get', side_effect=fake_get):
            response = self.client.get('/api/weather/?city=Guntur')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['city'], 'Guntur')
        self.assertEqual(data['description'], 'Freezing rain')
        self.assertEqual(data['daily'][0]['description'], 'Snow showers')
        self.assertEqual(data['daily'][0]['max'], 30.0)

    def test_weather_unknown_city_returns_404(self):
        from unittest import mock

        resp = mock.Mock()
        resp.raise_for_status = lambda: None
        resp.json.return_value = {}
        with mock.patch('portfolio.views.requests.get', return_value=resp):
            response = self.client.get('/api/weather/?city=Nowhereville')
        self.assertEqual(response.status_code, 404)

    def test_weather_endpoint_validation(self):
        response = self.client.get('/api/weather/')
        self.assertEqual(response.status_code, 400)

    def test_contact_create_validation(self):
        response = self.client.post('/api/contact/', {}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_contact_create_success(self):
        payload = {
            'name': 'Test User',
            'email': 'user@example.com',
            'message': 'This is a test message for contact endpoint.',
        }
        response = self.client.post('/api/contact/', payload, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(ContactMessage.objects.filter(email='user@example.com').exists())

    def test_contact_honeypot_blocks_spam(self):
        payload = {
            'name': 'Spam Bot',
            'email': 'bot@spammer.com',
            'message': 'Buy cheap crypto now',
            'website': 'https://spamlink.com',
        }
        response = self.client.post('/api/contact/', payload, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertFalse(response.json()['email_sent'])
        # Verify spam message was not saved to database
        self.assertFalse(ContactMessage.objects.filter(email='bot@spammer.com').exists())

    def test_rag_ask_requires_file_and_question(self):
        response = self.client.post('/api/rag/ask/', {})
        self.assertEqual(response.status_code, 400)

    def test_rag_ask_with_text_file(self):
        test_file = SimpleUploadedFile('sample.txt', b'Siva is a software engineer.', content_type='text/plain')
        response = self.client.post(
            '/api/rag/ask/',
            {'question': 'Who is Siva?', 'file': test_file},
            format='multipart',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('answer', data)
        self.assertIn('chunks_used', data)

    def test_rag_ask_finds_answer_deep_in_document(self):
        filler = ' '.join(f'Section {i} describes general company background and history.' for i in range(60))
        text = filler + ' Every full-time employee receives 24 days of paid leave per year. ' + filler
        test_file = SimpleUploadedFile('policy.txt', text.encode(), content_type='text/plain')
        response = self.client.post(
            '/api/rag/ask/',
            {'question': 'How many days of paid leave do employees get?', 'file': test_file},
            format='multipart',
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('24 days of paid leave', response.json()['answer'])

    def test_rag_ask_summary_opens_with_document_start(self):
        test_file = SimpleUploadedFile('doc.txt', b'Acme builds rockets. It was founded in 1999. Offices are in Texas.', content_type='text/plain')
        response = self.client.post('/api/rag/ask/', {'question': 'Summarize this document.', 'file': test_file}, format='multipart')
        self.assertIn('Acme builds rockets', response.json()['answer'])

    def test_health_check(self):
        response = self.client.get('/api/health/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'healthy')
        self.assertEqual(data['database'], 'connected')

    def test_api_docs(self):
        response = self.client.get('/api/docs/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('endpoints', data)
        self.assertGreaterEqual(len(data['endpoints']), 5)

    def test_rag_stream_endpoint(self):
        test_file = SimpleUploadedFile('sample.txt', b'LangChain and Ollama power local RAG.', content_type='text/plain')
        response = self.client.post(
            '/api/rag/stream/',
            {'question': 'What powers local RAG?', 'file': test_file},
            format='multipart',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/event-stream')
        # Consume stream chunks
        content = b''.join(response.streaming_content).decode('utf-8')
        self.assertIn('data:', content)
        self.assertIn('"type": "done"', content)

    def test_copilot_chat_endpoint(self):
        response = self.client.post(
            '/api/copilot/chat/',
            {'message': 'What is Siva\'s tech stack?'},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('answer', data)
        self.assertIn('suggestions', data)
        self.assertIn('author', data)
        self.assertIn('Django', data['answer'])

    def test_copilot_stream_endpoint(self):
        response = self.client.post(
            '/api/copilot/stream/',
            {'message': 'Tell me how to contact him'},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/event-stream')
        content = b''.join(response.streaming_content).decode('utf-8')
        self.assertIn('data:', content)
        self.assertIn('"type": "start"', content)
        self.assertIn('"type": "done"', content)

