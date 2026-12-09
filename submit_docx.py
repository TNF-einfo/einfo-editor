"""Entry point the shells run on Windows (`py/submit_docx.py` in the zip, see mcpb/submit/update.mjs); the program is
einfo_submit.py. Delete it only after a shell that runs einfo_submit.py itself has shipped and releases require that shell
as the minimum version; until then, old shells need this file in every Windows zip."""
if __name__ == "__main__":
    import einfo_submit
    einfo_submit.main()
else:                                  # an import gets the real module, not a second copy
    import sys
    import einfo_submit
    sys.modules[__name__] = einfo_submit
