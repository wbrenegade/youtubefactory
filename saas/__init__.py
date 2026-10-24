"""YouTubeFactory SaaS layer (Phase 16).

The existing factory engine (scripts/youtube_factory, ui/backend) is reused as a service. This package adds the multi-tenant
customer/billing/cloud layer around it. LOCAL mode (the desktop Control Center in ui/backend) does not import this package.
"""
