"""Tests de _page_image_source : selection de l'image d'une page du livre.

Le nom de l'objet dans le bucket n'est pas impose (des livres anciens portent
un nom de scene ou un identifiant different de celui de la page). On verifie
donc l'acceptation des noms reels constates en production et le refus de tout
ce qui sort du dossier du livre.
"""
import os
import unittest
from uuid import uuid4

os.environ.setdefault("SUPABASE_URL", "https://exemple.supabase.co")
os.environ.setdefault("SUPABASE_KEY", "cle-de-test")
os.environ.setdefault("API_SECRET", "secret-de-test")

import app  # noqa: E402  (import apres les variables d'environnement)

RACINE = "/storage/v1/object/public/images"


class PageImageSourceTest(unittest.TestCase):
    def setUp(self):
        self.livre = str(uuid4())
        self.page = str(uuid4())

    def url(self, objet, hote="auth.piklostudio.com"):
        return f"https://{hote}{RACINE}/{self.livre}/{objet}"

    def test_nom_de_page(self):
        self.assertEqual(
            app._page_image_source(self.livre, {"id": self.page, "image_url": self.url(self.page + ".png")}),
            f"{app.SUPABASE_URL.rstrip('/')}{RACINE}/{self.livre}/{self.page}.png",
        )

    def test_suffixe_de_version(self):
        attendu = f"{app.SUPABASE_URL.rstrip('/')}{RACINE}/{self.livre}/{self.page}-v2.png"
        self.assertEqual(
            app._page_image_source(self.livre, {"id": self.page, "image_url": self.url(self.page + "-v2.png")}),
            attendu,
        )

    def test_nom_etranger_dans_le_dossier_du_livre(self):
        # Cas reel : image stockee sous un identifiant qui n'est pas celui de la page.
        objet = str(uuid4()) + ".png"
        self.assertEqual(
            app._page_image_source(self.livre, {"id": self.page, "image_url": self.url(objet)}),
            f"{app.SUPABASE_URL.rstrip('/')}{RACINE}/{self.livre}/{objet}",
        )

    def test_nom_de_scene(self):
        # Cas reel : livre ancien dont les images portent un nom de scene.
        objet = "tea-scene-04-canvas.png"
        self.assertEqual(
            app._page_image_source(self.livre, {"id": self.page, "image_url": self.url(objet)}),
            f"{app.SUPABASE_URL.rstrip('/')}{RACINE}/{self.livre}/{objet}",
        )

    def test_version_webp_et_parametre_de_cache(self):
        objet = "tea-scene-17-mirror.webp"
        self.assertEqual(
            app._page_image_source(
                self.livre, {"id": self.page, "image_url": self.url(objet) + "?v=2026-12-28T21:04:19Z"}
            ),
            f"{app.SUPABASE_URL.rstrip('/')}{RACINE}/{self.livre}/{objet}?v=2026-12-28T21%3A04%3A19Z",
        )

    def test_ancien_stockage_a_la_racine_du_bucket(self):
        url = f"https://auth.piklostudio.com{RACINE}/{self.page}.png"
        self.assertEqual(
            app._page_image_source(self.livre, {"id": self.page, "image_url": url}),
            f"{app.SUPABASE_URL.rstrip('/')}{RACINE}/{self.page}.png",
        )

    def test_autre_livre_refuse(self):
        autre = str(uuid4())
        url = f"https://auth.piklostudio.com{RACINE}/{autre}/{self.page}.png"
        with self.assertRaises(ValueError) as ctx:
            app._page_image_source(self.livre, {"id": self.page, "image_url": url})
        self.assertIn("hors stockage du livre", str(ctx.exception))

    def test_sous_dossier_refuse(self):
        url = self.url("sous-dossier/image.png")
        with self.assertRaises(ValueError) as ctx:
            app._page_image_source(self.livre, {"id": self.page, "image_url": url})
        self.assertIn("hors de la page", str(ctx.exception))

    def test_traversee_de_chemin_refusee(self):
        url = self.url("..%2F..%2Fautre.png")
        with self.assertRaises(ValueError):
            app._page_image_source(self.livre, {"id": self.page, "image_url": url})

    def test_extension_inconnue_refusee(self):
        url = self.url(self.page + ".gif")
        with self.assertRaises(ValueError) as ctx:
            app._page_image_source(self.livre, {"id": self.page, "image_url": url})
        self.assertIn("hors de la page", str(ctx.exception))

    def test_schema_non_https_refuse(self):
        url = f"http://auth.piklostudio.com{RACINE}/{self.livre}/{self.page}.png"
        with self.assertRaises(ValueError) as ctx:
            app._page_image_source(self.livre, {"id": self.page, "image_url": url})
        self.assertIn("non reconnue", str(ctx.exception))

    def test_url_absente_refusee(self):
        with self.assertRaises(ValueError):
            app._page_image_source(self.livre, {"id": self.page, "image_url": None})


if __name__ == "__main__":
    unittest.main()
