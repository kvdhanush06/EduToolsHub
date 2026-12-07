# EduToolsHub

## Short Description

EduToolsHub is a server-rendered Django workspace for organizing study plans, tasks, homework, notes, calendars, learning resources, and review practice in one account-scoped application.

## Main Features

- Plan tasks, homework, deadlines, recurring work, and study sessions from an account-specific dashboard.
- Create and organize notes with folders, tags, search, revisions, and private attachments.
- Manage calendar events and study plans, including recurring events and ICS import and export.
- Practice with flashcards, scheduled reviews, quizzes, goals, and session history.
- Discover and save learning resources from supported external services.
- Use optional server-configured AI tutoring for questions, note summaries, and reviewed flashcard drafts.
- Export and restore workspace data, including private attachments.

## Project Layout

~~~
edutoolshub/
├── manage.py                 Django management entry point
├── edutoolshub/              Settings, URLs, ASGI and WSGI
├── dashboard/                Application, domain helpers, templates and migrations
└── static/                   CSS, JavaScript, images and PWA assets
tools/                         Project utilities
requirements.txt               Python dependencies
.env.example                  Local environment template
~~~

## Local Development

From the repository root in PowerShell:

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
Set-Location edutoolshub
..\.venv\Scripts\python.exe manage.py migrate
..\.venv\Scripts\python.exe manage.py runserver
~~~

Open http://127.0.0.1:8000/ in a browser. Keep real credentials in environment variables and out of Git.

## Production Builds

Django does not require a separate frontend bundle build. From the edutoolshub/ directory, collect static assets, apply database migrations, and start the WSGI application:

~~~sh
python manage.py collectstatic --noinput
python manage.py migrate
gunicorn edutoolshub.wsgi:application
~~~

Set production secrets, hosts, HTTPS settings, and persistent storage in the deployment environment.

## License

MIT. See the LICENSE file.

## Live Links

- Hosted app: [edutoolshub.onrender.com](https://edutoolshub.onrender.com/)
- AllKVD product site: [edutoolshub.allkvd.dev](https://edutoolshub.allkvd.dev/)

## Creator

- GitHub: [kvdhanush06](https://github.com/kvdhanush06)
- Personal portfolio: [portfolio.allkvd.dev](https://portfolio.allkvd.dev/)
- AllKVD landing page: [allkvd.dev](https://allkvd.dev/)
