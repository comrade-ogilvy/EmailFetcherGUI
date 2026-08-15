"""The logger every component writes to.

Kept in its own module so that each component can import it without pulling in
the rest of the package -- and so the GUI can attach a handler to exactly one
logger and see output from all of them.
"""

import logging

LOG = logging.getLogger("emailfetcher")
