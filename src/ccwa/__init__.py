# feature_ids: APP-03, APP-04, NFR-05
"""CCWA 0.5 package. Importing the package does not start services."""

if __name__ != "ccwa":
    raise ImportError("Import the package as ccwa, never as src.ccwa")
