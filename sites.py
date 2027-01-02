"""Serves the public sites from the main app's process, picked by the request's Host header.

Each site stays its own Flask app (own routes, cookies and static files), so the public
domains never expose staff pages. Any other host gets the main app.
Extra hosts (comma-separated) can be added with OFFERS_HOSTS and REVIEWS_HOSTS.
"""
import os
import threading


def _offers():
    from hotel_offers.standalone import create_public_app
    return create_public_app()


def _reviews():
    from reviews import create_reviews_app
    return create_reviews_app()


SITES = {
    "offers": (_offers, "OFFERS_HOSTS", "elevate.timetours.in"),
    "reviews": (_reviews, "REVIEWS_HOSTS", "reviews.timetours.in,r.timetours.in"),
}


class SiteRouter:
    def __init__(self, main_wsgi, sites=SITES):
        self._main = main_wsgi
        self._factories = {name: factory for name, (factory, _, _) in sites.items()}
        self._hosts = {}
        for name, (_, env, default) in sites.items():
            for host in f"{default},{os.getenv(env, '')}".split(","):
                if host.strip():
                    self._hosts[host.strip().lower()] = name
        self._apps = {}
        self._lock = threading.Lock()

    def _site(self, name):
        # Built on first use, so a broken public site cannot stop the main app from starting.
        if name not in self._apps:
            with self._lock:
                if name not in self._apps:
                    self._apps[name] = self._factories[name]()
        return self._apps[name]

    def __call__(self, environ, start_response):
        host = environ.get("HTTP_HOST", "").split(":")[0].rstrip(".").lower()
        name = self._hosts.get(host)
        return (self._site(name) if name else self._main)(environ, start_response)
