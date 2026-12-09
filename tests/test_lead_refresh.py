import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import research_agent as agent
import scout_static as scout
from lead_records import CURATED, RESEARCH, curated_records, merge_project_records


class LeadRefreshTests(unittest.TestCase):
    def setUp(self):
        self.curated = curated_records(scout.DATA)
        self.stiklestad = self.curated[0]

    def test_curated_lead_survives_scout_cap_and_research_refresh(self):
        high_scoring = [
            {'id': f'other-{i}', 'source_url': f'https://example.org/{i}', 'score': 99}
            for i in range(510)
        ]
        researched = {
            'id': 'agent-previous', 'source_key': RESEARCH, 'external_id': 'previous',
            'title': 'A different funded permanent exhibition', 'stage': 'Lead', 'score': 25,
            'source_url': 'https://other-museum.example/announcement',
        }
        merged, _ = scout.merge([researched], high_scoring)
        self.assertIn(self.stiklestad, merged)
        self.assertIn(researched, merged)
        self.assertEqual(len(merged), 502)
        repeated = merge_project_records(merged, [], self.curated)
        self.assertIn(researched, repeated)

    def test_cross_source_duplicates_do_not_replace_curated_project_or_hide_tender(self):
        article = self.stiklestad['documents'][2]['url']
        duplicates = [
            {'id': 'automatic', 'source_key': RESEARCH, 'stage': 'Expected',
             'source_url': article + '?utm_source=news'},
            {'id': 'news', 'source_key': 'search_pitch', 'stage': 'Pitch',
             'source_url': 'https://example.net/story', 'title': 'Stiklestadfortællinger – et slag'},
        ]
        tender = {'id': 'ted-real-notice', 'source_key': 'ted', 'stage': 'Live Tender',
                  'source_url': 'https://ted.europa.eu/example', 'title': self.stiklestad['title']}
        output, _ = scout.merge([], duplicates + [tender])
        self.assertEqual({o['id'] for o in output}, {self.stiklestad['id'], tender['id']})
        self.assertEqual(next(o for o in output if o['source_key'] == CURATED), self.stiklestad)

    def test_rediscovery_keeps_identity_preferences_and_sources(self):
        earlier = {
            'id': 'first-id', 'project_id': 'first-project', 'external_id': 'first-project',
            'source_key': RESEARCH, 'source_url': 'https://museum.example/first',
            'title': 'Yarrow Theatre Museum Funding Approved', 'stage': 'Lead',
            'watched': True, 'rejected': True, 'confidence': 67,
            'evidence': [{'source_url': 'https://museum.example/first'}],
        }
        update = {
            **earlier, 'id': 'new-id', 'project_id': 'new-project', 'external_id': 'new-project',
            'watched': False, 'rejected': False, 'confidence': 90,
            'title': 'Yarrow Theatre Museum redevelopment funding',
            'source_url': 'https://funder.example/yarrow',
            'evidence': [{'source_url': 'https://funder.example/yarrow'}],
        }
        records = merge_project_records([earlier], [update], [])
        self.assertEqual(len(records), 1)
        result = records[0]
        self.assertEqual((result['id'], result['project_id']), ('first-id', 'first-project'))
        self.assertTrue(result['watched'] and result['rejected'])
        self.assertEqual(result['confidence'], 90)
        self.assertEqual(len(result['evidence']), 2)

    def test_fresh_search_listing_cannot_revive_old_publisher_story(self):
        article = 'https://museum.example/old-project'
        source = {'name': 'Search', 'query': 'new exhibition', 'market': 'en-GB', 'country': ''}
        row = {'url': article, 'title': 'Museum confirms new permanent exhibition',
               'description': 'Funding secured for an interactive exhibition.',
               'date': agent.now(), 'engine': 'Bing News'}
        body = '<meta property="article:published_time" content="2017-04-04">'
        with patch.object(agent, 'bing_news_search', return_value=[row]):
            with patch.object(agent, 'get_text', return_value=body):
                signals, successes, errors = agent.discover({'news_searches': [source]})
        self.assertEqual((signals, successes, errors), ([], 1, []))

    def test_publisher_archive_and_norwegian_scope_generate_early_lead(self):
        source = {
            'name': 'Norwegian museum archive', 'url': 'https://museum.example/aktuelt/',
            'article_path': r'^/2026/\d{2}/[^/]+/$', 'country': 'Norway',
            'organization': 'Fjordbyen Kultursenter',
        }
        article_url = 'https://museum.example/2026/11/fjordbyen/'
        pages = {
            source['url']: '<a href="/2026/11/fjordbyen/"><h2>Fjordbyen for fremtiden</h2></a>'
                           '<a href="https://elsewhere.example/2026/11/spam/">Skip offsite</a>',
            article_url: '<main>Fjordbyen får 10 millioner til ny hovedutstilling ved museet. '
                         'Utstillingen skal bruke interaktiv digital formidling. Mål: 2030.</main>',
        }
        with patch.object(agent, 'get_text', side_effect=lambda url, timeout: pages[url]):
            raw, successes, errors = agent.discover({'announcement_pages': [source]})
        self.assertEqual((successes, errors), (1, []))
        projects = agent.build_projects(raw)
        self.assertEqual(len(projects), 1)
        self.assertEqual((projects[0]['stage'], projects[0]['country']), ('Lead', 'Norway'))
        self.assertEqual(projects[0]['source_url'], article_url)
        self.assertIn('digital formidling', projects[0]['prediction']['fit_terms'])
        self.assertEqual(projects[0]['prediction']['opening_years'], [2030])
        self.assertFalse(projects[0]['verified'])


if __name__ == '__main__':
    unittest.main()
