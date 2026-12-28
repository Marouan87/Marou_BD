"""
API Flask - Assemblage PDF livre illustre (version IMPRESSION Gelato)
POST /generate-pdf  { "histoire_id": "uuid" }
Reponse : { "pdf_url": "...", "cover_url": "..." }
Format Gelato hardcover carre 20x20 cm, 30 pages interieures :
- Deux fichiers PDF distincts :
  1. PDF interieur  : 31 pages de 200x200 mm
     - Page 1       : endpaper blanc (non imprimable)
     - Page 2       : faux-titre
     - Page 3       : dedicace (message parent ou phrase generique)
     - Pages 4-27   : histoire 12 scenes (texte + illustration)
     - Page 28      : pourquoi c'est parfait pour [prenom] (sur mesure)
     - Page 29      : page marketing (3 univers + QR code)
     - Page 30      : ce que cette histoire apporte (benefices)
     - Page 31      : endpaper blanc (non imprimable)
  2. PDF couverture : wraparound 458x246 mm

Multilingue : les textes fixes d'habillage sont localises via LOCALE selon
histoire.contenu.langue (repli 'fr'). Le contenu de l'histoire (titre, legendes,
reassurance) est deja traduit en amont (app Next.js) et n'est pas retraduit ici.
"""
import os
import re
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import UUID
import io
import json
import requests
import tempfile
import qrcode
from flask import Flask, request, jsonify
from reportlab.pdfgen import canvas
from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import Drawing, Group
from reportlab.graphics.svgpath import SvgPath
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from functools import lru_cache
from reportlab.lib.colors import HexColor, Color
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from PIL import Image as PILImage, ImageDraw as PILDraw, ImageFilter as PILFilter
app = Flask(__name__)
# ── Polices ──────────────────────────────────────────────────────────────────
_FONT_DIR = os.path.dirname(os.path.abspath(__file__))
_SYS_DIR  = "/usr/share/fonts/truetype/dejavu"
def _font_path(filename):
    local = os.path.join(_FONT_DIR, filename)
    if os.path.exists(local):
        return local
    return os.path.join(_SYS_DIR, filename)
pdfmetrics.registerFont(TTFont("DejaVu",         _font_path("DejaVuSans.ttf")))
pdfmetrics.registerFont(TTFont("DejaVu-Bold",    _font_path("DejaVuSans-Bold.ttf")))
pdfmetrics.registerFont(TTFont("DejaVu-Oblique", _font_path("DejaVuSans-Oblique.ttf")))
def _register_brand_fonts():
    brand = {
        "Quicksand-Bold": ("Quicksand-Bold.ttf",  "DejaVu-Bold"),
        "Nunito":         ("Nunito-Regular.ttf",   "DejaVu"),
        "Nunito-Bold":    ("Nunito-Bold.ttf",      "DejaVu-Bold"),
        "Nunito-Italic":  ("Nunito-Italic.ttf",    "DejaVu-Oblique"),
    }
    resolved = {}
    for name, (filename, fallback) in brand.items():
        path = _font_path(filename)
        if os.path.exists(path):
            pdfmetrics.registerFont(TTFont(name, path))
            resolved[name] = name
        else:
            resolved[name] = fallback
    return resolved
BRAND_FONTS = _register_brand_fonts()
F_TITLE  = BRAND_FONTS["Quicksand-Bold"]
F_BODY   = BRAND_FONTS["Nunito"]
F_BODY_B = BRAND_FONTS["Nunito-Bold"]
F_ITALIC = BRAND_FONTS["Nunito-Italic"]
# ── Config ───────────────────────────────────────────────────────────────────
SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
API_SECRET   = os.environ.get("API_SECRET", "")
HEADERS = {
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "apikey": SUPABASE_KEY,
}
# ── Dimensions ───────────────────────────────────────────────────────────────
PAGE_MM       = 200
PAGE          = PAGE_MM * mm          # zone de contenu sure (composition pensee ici)
BLEED         = 3 * mm                # fond perdu requis par Gelato (3 mm par cote)
PAGE_FULL     = PAGE + 2 * BLEED      # taille physique reelle de la page = 206 mm
SAFE          = 10 * mm
TEXT_MARGIN_X = 20 * mm
# Wraparound couverture (API Gelato cover-dimensions, pageCount=32)
WRAP_W = 458.0 * mm
WRAP_H = 246.0 * mm
CONTENT_BACK_X_MM  = 20.0
CONTENT_BACK_W_MM  = 198.0
CONTENT_BACK_H_MM  = 206.0
CONTENT_BACK_Y_MM  = 20.0
SPINE_X_MM         = 226.0
SPINE_W_MM         = 6.0
CONTENT_FRONT_X_MM = 240.0
CONTENT_FRONT_W_MM = 198.0
CONTENT_FRONT_H_MM = 206.0
CONTENT_FRONT_Y_MM = 20.0
NB_SCENES = 12
TARGET_PX = 2362
TEXT_FONT = F_BODY
TEXT_SIZE = 22
PALETTE = [
    ("#D2774B", "#FFFFFF"),
    ("#FFF7EE", "#38302A"),
    ("#F4E8D6", "#5A4632"),
    ("#F6E3DE", "#6A4138"),
    ("#E7EDE3", "#3C4A36"),
    ("#E4ECF2", "#33414E"),
]
PALETTE_DEFAUT = 0
# ── Assets statiques page marketing ──────────────────────────────────────────
UNIVERS_MARKETING = [
    {
        "titre": "Lana offre sa tetine a la fee",
        "url": "https://nrqvexaulphzjtjkczje.supabase.co/storage/v1/object/public/images/Lana_Cov.png",
    },
    {
        "titre": "Nael arrive au Maroc",
        "url": "https://nrqvexaulphzjtjkczje.supabase.co/storage/v1/object/public/images/Nael_Cov.png",
    },
    {
        "titre": "Noah a une petite soeur !",
        "url": "https://nrqvexaulphzjtjkczje.supabase.co/storage/v1/object/public/images/Noah_Couv.png",
    },
]
BRAND_SITE = "piklostudio.com"
C_CREME    = "#FFF7EE"
C_ORANGE   = "#D2774B"
C_BRUN     = "#38302A"
C_GRIS     = "#9A9AA8"
C_SURTITRE = "#F0C99B"

# ── Localisation des textes fixes d'habillage ────────────────────────────────
# Cle = langue (fr/en/es/de/it/pt). histoire.contenu.langue determine la langue,
# repli 'fr'. Les segments de l'a-propos sont des listes de (texte, gras).
# Le contenu de l'histoire (titre, legendes, reassurance) est deja localise en
# amont : seul l'habillage fixe est traduit ici.
_T = True
_F = False
LOCALE = {
    "fr": {
        "dedicace_defaut": "Cette histoire a été créee specialement pour toi. Que tu la lises mille fois, elle sera toujours la tienne.",
        "pourquoi_surtitre": "SUR MESURE",
        "pourquoi_titre": "Pourquoi c'est parfait pour {prenom} ?",
        "enfant_vous": "votre enfant",
        "enfant_tu": "ton enfant",
        "mktg_surtitre": "DECOUVREZ NOS HISTOIRES",
        "mktg_titre": "Encore plus d'aventures !",
        "mktg_cta_surtitre": "OFFRIR UNE HISTOIRE",
        "mktg_cta_titre": "Et si la prochaine aventure etait la sienne ?",
        "mktg_cta_sub": "Scannez le code pour creer un livre ou votre enfant devient le heros.",
        "benefices_surtitre": "LES BIENFAITS DE CETTE HISTOIRE",
        "benefices_titre": "Ce que cette histoire apporte",
        "footer_edition": "Édition personnalisée · Imprimé en France · 2026",
        "footer_ia": "Histoire et illustrations générées par intelligence artificielle.",
        "footer_ia_court": "Illustrations générées par intelligence artificielle.",
        "apropos_surtitre": "L'HISTOIRE DE PIKLO",
        "apropos_titre": "Tout a commencé avec Nael.",
        "apropos_p1": [("À deux ans, mon fils avait peur du loup le soir. Pour le rassurer, on lui répétait que nos deux chats, ", _F), ("Moon", _T), (" et ", _F), ("Naya", _T), (", veillaient sur lui.", _F)],
        "apropos_quote": "Une nuit, je me suis dit : et si je lui offrais une histoire où ce sont vraiment eux, ses gardiens à lui, qui le protègent ?",
        "apropos_p2": [("Créatif passionné de nouvelles technologies, j'ai voulu donner à chaque enfant ce que je cherchais pour le mien : un livre où il est le héros, entouré de ce qui le rassure, dans une histoire qui lui ressemble vraiment.", _F)],
        "apropos_p3": [("Piklo", _T), (" est né de cette idée simple. Que chaque enfant puisse se reconnaître, page après page, et grandir un peu plus à chaque lecture.", _F)],
        "apropos_role": "Fondateur de Piklo",
        "souvenir_surtitre": "RIEN QU'À NOUS",
        "souvenir_titre": "Le souvenir de cette lecture",
        "souvenir_date": "Première lecture le",
        "souvenir_age": "{prenom} avait",
        "souvenir_ans": "ans",
        "souvenir_lupar": "Lu par",
        "souvenir_passage": "Son passage préféré",
        "souvenir_mot": "Un petit mot à garder toute la vie",
        "cover_surtitre": "UNE HISTOIRE PERSONNALISEE",
        "cover_back_surtitre": "L'HISTOIRE",
        "cover_accroche_defaut": "Une histoire rien qu'à lui",
        "cover_mention": "Une histoire créée spécialement pour ",
    },
    "en": {
        "dedicace_defaut": "This story was created especially for you. Read it a thousand times, it will always be yours.",
        "pourquoi_surtitre": "TAILOR-MADE",
        "pourquoi_titre": "Why it's perfect for {prenom}?",
        "enfant_vous": "your child",
        "enfant_tu": "your child",
        "mktg_surtitre": "DISCOVER OUR STORIES",
        "mktg_titre": "Even more adventures!",
        "mktg_cta_surtitre": "GIVE A STORY",
        "mktg_cta_titre": "What if the next adventure were theirs?",
        "mktg_cta_sub": "Scan the code to create a book where your child becomes the hero.",
        "benefices_surtitre": "THE BENEFITS OF THIS STORY",
        "benefices_titre": "What this story brings",
        "footer_edition": "Personalised edition · Printed in France · 2026",
        "footer_ia": "Story and illustrations generated by artificial intelligence.",
        "footer_ia_court": "Illustrations generated by artificial intelligence.",
        "apropos_surtitre": "THE PIKLO STORY",
        "apropos_titre": "It all started with Nael.",
        "apropos_p1": [("At two years old, my son was afraid of the wolf at night. To reassure him, we kept telling him that our two cats, ", _F), ("Moon", _T), (" and ", _F), ("Naya", _T), (", were watching over him.", _F)],
        "apropos_quote": "One night I thought: what if I gave him a story where they are truly the ones, his very own guardians, who protect him?",
        "apropos_p2": [("A creative mind passionate about new technologies, I wanted to give every child what I was looking for for my own: a book where he is the hero, surrounded by what reassures him, in a story that truly looks like him.", _F)],
        "apropos_p3": [("Piklo", _T), (" was born from this simple idea. That every child can recognise themselves, page after page, and grow a little more with each reading.", _F)],
        "apropos_role": "Founder of Piklo",
        "souvenir_surtitre": "JUST OURS",
        "souvenir_titre": "The memory of this reading",
        "souvenir_date": "First read on",
        "souvenir_age": "{prenom} was",
        "souvenir_ans": "years old",
        "souvenir_lupar": "Read by",
        "souvenir_passage": "Their favourite part",
        "souvenir_mot": "A little note to keep for life",
        "cover_surtitre": "A PERSONALISED STORY",
        "cover_back_surtitre": "THE STORY",
        "cover_accroche_defaut": "A story all his own",
        "cover_mention": "A story created especially for ",
    },
    "es": {
        "dedicace_defaut": "Esta historia fue creada especialmente para ti. Aunque la leas mil veces, siempre será tuya.",
        "pourquoi_surtitre": "A MEDIDA",
        "pourquoi_titre": "¿Por qué es perfecto para {prenom}?",
        "enfant_vous": "tu pequeño",
        "enfant_tu": "tu pequeño",
        "mktg_surtitre": "DESCUBRE NUESTRAS HISTORIAS",
        "mktg_titre": "¡Aún más aventuras!",
        "mktg_cta_surtitre": "REGALA UNA HISTORIA",
        "mktg_cta_titre": "¿Y si la próxima aventura fuera la suya?",
        "mktg_cta_sub": "Escanea el código para crear un libro donde tu pequeño es el héroe.",
        "benefices_surtitre": "LOS BENEFICIOS DE ESTA HISTORIA",
        "benefices_titre": "Lo que aporta esta historia",
        "footer_edition": "Edición personalizada · Impreso en Francia · 2026",
        "footer_ia": "Historia e ilustraciones generadas por inteligencia artificial.",
        "footer_ia_court": "Ilustraciones generadas por inteligencia artificial.",
        "apropos_surtitre": "LA HISTORIA DE PIKLO",
        "apropos_titre": "Todo empezó con Nael.",
        "apropos_p1": [("A los dos años, mi hijo tenía miedo del lobo por la noche. Para tranquilizarlo, le repetíamos que nuestros dos gatos, ", _F), ("Moon", _T), (" y ", _F), ("Naya", _T), (", velaban por él.", _F)],
        "apropos_quote": "Una noche pensé: ¿y si le regalara una historia donde ellos son de verdad sus propios guardianes, los que lo protegen?",
        "apropos_p2": [("Creativo apasionado por las nuevas tecnologías, quise dar a cada niño lo que buscaba para el mío: un libro donde es el héroe, rodeado de lo que lo tranquiliza, en una historia que de verdad se le parece.", _F)],
        "apropos_p3": [("Piklo", _T), (" nació de esta idea sencilla. Que cada niño pueda reconocerse, página tras página, y crecer un poco más con cada lectura.", _F)],
        "apropos_role": "Fundador de Piklo",
        "souvenir_surtitre": "SOLO NUESTRO",
        "souvenir_titre": "El recuerdo de esta lectura",
        "souvenir_date": "Primera lectura el",
        "souvenir_age": "{prenom} tenía",
        "souvenir_ans": "años",
        "souvenir_lupar": "Leído por",
        "souvenir_passage": "Su parte favorita",
        "souvenir_mot": "Unas palabras para guardar toda la vida",
        "cover_surtitre": "UNA HISTORIA PERSONALIZADA",
        "cover_back_surtitre": "LA HISTORIA",
        "cover_accroche_defaut": "Una historia solo suya",
        "cover_mention": "Una historia creada especialmente para ",
    },
    "de": {
        "dedicace_defaut": "Diese Geschichte wurde eigens für dich gemacht. Lies sie tausendmal, sie wird immer deine sein.",
        "pourquoi_surtitre": "MASSGESCHNEIDERT",
        "pourquoi_titre": "Warum ist es perfekt für {prenom}?",
        "enfant_vous": "Ihr Kind",
        "enfant_tu": "dein Kind",
        "mktg_surtitre": "ENTDECKEN SIE UNSERE GESCHICHTEN",
        "mktg_titre": "Noch mehr Abenteuer!",
        "mktg_cta_surtitre": "EINE GESCHICHTE SCHENKEN",
        "mktg_cta_titre": "Und wenn das nächste Abenteuer seins wäre?",
        "mktg_cta_sub": "Scannen Sie den Code, um ein Buch zu gestalten, in dem Ihr Kind zum Helden wird.",
        "benefices_surtitre": "DIE VORZÜGE DIESER GESCHICHTE",
        "benefices_titre": "Was diese Geschichte schenkt",
        "footer_edition": "Personalisierte Ausgabe · Gedruckt in Frankreich · 2026",
        "footer_ia": "Geschichte und Illustrationen wurden mit künstlicher Intelligenz erstellt.",
        "footer_ia_court": "Illustrationen mit künstlicher Intelligenz erstellt.",
        "apropos_surtitre": "DIE GESCHICHTE VON PIKLO",
        "apropos_titre": "Alles begann mit Nael.",
        "apropos_p1": [("Mit zwei Jahren hatte mein Sohn abends Angst vor dem Wolf. Um ihn zu beruhigen, sagten wir ihm immer wieder, dass unsere beiden Katzen, ", _F), ("Moon", _T), (" und ", _F), ("Naya", _T), (", über ihn wachten.", _F)],
        "apropos_quote": "Eines Nachts dachte ich: Was, wenn ich ihm eine Geschichte schenke, in der wirklich sie, seine ganz eigenen Beschützer, auf ihn aufpassen?",
        "apropos_p2": [("Als kreativer Kopf mit Leidenschaft für neue Technologien wollte ich jedem Kind das geben, was ich für meines suchte: ein Buch, in dem es der Held ist, umgeben von dem, was es beruhigt, in einer Geschichte, die ihm wirklich ähnelt.", _F)],
        "apropos_p3": [("Piklo", _T), (" entstand aus dieser einfachen Idee. Dass sich jedes Kind wiedererkennen kann, Seite für Seite, und mit jedem Lesen ein wenig mehr wächst.", _F)],
        "apropos_role": "Gründer von Piklo",
        "souvenir_surtitre": "GANZ FÜR UNS",
        "souvenir_titre": "Die Erinnerung an dieses Vorlesen",
        "souvenir_date": "Erstes Vorlesen am",
        "souvenir_age": "{prenom} war",
        "souvenir_ans": "Jahre",
        "souvenir_lupar": "Vorgelesen von",
        "souvenir_passage": "Seine Lieblingsstelle",
        "souvenir_mot": "Ein paar Zeilen fürs ganze Leben",
        "cover_surtitre": "EINE PERSÖNLICHE GESCHICHTE",
        "cover_back_surtitre": "DIE GESCHICHTE",
        "cover_accroche_defaut": "Eine Geschichte ganz für ihn",
        "cover_mention": "Eine Geschichte, eigens gemacht für ",
    },
    "it": {
        "dedicace_defaut": "Questa storia è stata creata apposta per te. Leggila mille volte, sarà sempre la tua.",
        "pourquoi_surtitre": "SU MISURA",
        "pourquoi_titre": "Perché è perfetto per {prenom}?",
        "enfant_vous": "il tuo bambino",
        "enfant_tu": "il tuo bambino",
        "mktg_surtitre": "SCOPRI LE NOSTRE STORIE",
        "mktg_titre": "Ancora più avventure!",
        "mktg_cta_surtitre": "REGALA UNA STORIA",
        "mktg_cta_titre": "E se la prossima avventura fosse la sua?",
        "mktg_cta_sub": "Scansiona il codice per creare un libro in cui il tuo bambino diventa l'eroe.",
        "benefices_surtitre": "I BENEFICI DI QUESTA STORIA",
        "benefices_titre": "Ciò che questa storia offre",
        "footer_edition": "Edizione personalizzata · Stampato in Francia · 2026",
        "footer_ia": "Storia e illustrazioni generate dall'intelligenza artificiale.",
        "footer_ia_court": "Illustrazioni generate dall'intelligenza artificiale.",
        "apropos_surtitre": "LA STORIA DI PIKLO",
        "apropos_titre": "Tutto è cominciato con Nael.",
        "apropos_p1": [("A due anni, mio figlio aveva paura del lupo la sera. Per rassicurarlo, gli ripetevamo che i nostri due gatti, ", _F), ("Moon", _T), (" e ", _F), ("Naya", _T), (", vegliavano su di lui.", _F)],
        "apropos_quote": "Una notte mi sono detto: e se gli regalassi una storia in cui sono davvero loro, i suoi guardiani, a proteggerlo?",
        "apropos_p2": [("Creativo appassionato di nuove tecnologie, ho voluto dare a ogni bambino ciò che cercavo per il mio: un libro in cui è l'eroe, circondato da ciò che lo rassicura, in una storia che gli somiglia davvero.", _F)],
        "apropos_p3": [("Piklo", _T), (" è nato da questa idea semplice. Che ogni bambino possa riconoscersi, pagina dopo pagina, e crescere un po' di più a ogni lettura.", _F)],
        "apropos_role": "Fondatore di Piklo",
        "souvenir_surtitre": "SOLO NOSTRO",
        "souvenir_titre": "Il ricordo di questa lettura",
        "souvenir_date": "Prima lettura il",
        "souvenir_age": "{prenom} aveva",
        "souvenir_ans": "anni",
        "souvenir_lupar": "Letto da",
        "souvenir_passage": "Il suo passaggio preferito",
        "souvenir_mot": "Due parole da custodire per sempre",
        "cover_surtitre": "UNA STORIA PERSONALIZZATA",
        "cover_back_surtitre": "LA STORIA",
        "cover_accroche_defaut": "Una storia tutta sua",
        "cover_mention": "Una storia creata apposta per ",
    },
    "pt": {
        "dedicace_defaut": "Esta história foi criada especialmente para ti. Lê-la mil vezes, será sempre tua.",
        "pourquoi_surtitre": "À MEDIDA",
        "pourquoi_titre": "Porque é perfeito para {prenom}?",
        "enfant_vous": "o teu filho",
        "enfant_tu": "o teu filho",
        "mktg_surtitre": "DESCUBRA AS NOSSAS HISTÓRIAS",
        "mktg_titre": "Ainda mais aventuras!",
        "mktg_cta_surtitre": "OFEREÇA UMA HISTÓRIA",
        "mktg_cta_titre": "E se a próxima aventura fosse a dele?",
        "mktg_cta_sub": "Digitalize o código para criar um livro onde o seu filho é o herói.",
        "benefices_surtitre": "OS BENEFÍCIOS DESTA HISTÓRIA",
        "benefices_titre": "O que esta história traz",
        "footer_edition": "Edição personalizada · Impresso em França · 2026",
        "footer_ia": "História e ilustrações geradas por inteligência artificial.",
        "footer_ia_court": "Ilustrações geradas por inteligência artificial.",
        "apropos_surtitre": "A HISTÓRIA DA PIKLO",
        "apropos_titre": "Tudo começou com o Nael.",
        "apropos_p1": [("Aos dois anos, o meu filho tinha medo do lobo à noite. Para o tranquilizar, repetíamos-lhe que os nossos dois gatos, ", _F), ("Moon", _T), (" e ", _F), ("Naya", _T), (", velavam por ele.", _F)],
        "apropos_quote": "Uma noite pensei: e se lhe oferecesse uma história em que são mesmo eles, os seus próprios guardiões, que o protegem?",
        "apropos_p2": [("Criativo apaixonado por novas tecnologias, quis dar a cada criança o que procurava para o meu: um livro onde ele é o herói, rodeado do que o tranquiliza, numa história que se parece mesmo com ele.", _F)],
        "apropos_p3": [("Piklo", _T), (" nasceu desta ideia simples. Que cada criança se possa reconhecer, página após página, e crescer um pouco mais a cada leitura.", _F)],
        "apropos_role": "Fundador da Piklo",
        "souvenir_surtitre": "SÓ NOSSO",
        "souvenir_titre": "A recordação desta leitura",
        "souvenir_date": "Primeira leitura a",
        "souvenir_age": "{prenom} tinha",
        "souvenir_ans": "anos",
        "souvenir_lupar": "Lido por",
        "souvenir_passage": "A sua parte preferida",
        "souvenir_mot": "Umas palavras para guardar a vida toda",
        "cover_surtitre": "UMA HISTÓRIA PERSONALIZADA",
        "cover_back_surtitre": "A HISTÓRIA",
        "cover_accroche_defaut": "Uma história só dele",
        "cover_mention": "Uma história criada especialmente para ",
    },
}
def _loc(langue):
    """Renvoie le dictionnaire de libelles pour la langue (repli fr)."""
    code = (langue or "fr").lower()
    return LOCALE.get(code, LOCALE["fr"])
# ── Supabase ─────────────────────────────────────────────────────────────────
def fetch_histoire(histoire_id):
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/histoires",
        headers=HEADERS,
        params={
            "id": f"eq.{histoire_id}",
            "select": "id,titre,theme,contenu,reassurance,personnage_principal,dedicace,texte_revision",
        },
    )
    r.raise_for_status()
    data = r.json()
    if not data:
        raise ValueError(f"Histoire {histoire_id} introuvable")
    return data[0]
def fetch_pages(histoire_id):
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/pages",
        headers=HEADERS,
        params={
            "histoire_id": f"eq.{histoire_id}",
            "select": "id,numero,legende,image_url,statut",
            "order": "numero.asc",
        },
    )
    r.raise_for_status()
    return r.json()
def upload_pdf(pdf_bytes, filename):
    r = requests.post(
        f"{SUPABASE_URL}/storage/v1/object/pdfs/{filename}",
        headers={**HEADERS, "Content-Type": "application/pdf", "x-upsert": "true"},
        data=pdf_bytes,
    )
    r.raise_for_status()
    return f"{SUPABASE_URL}/storage/v1/object/public/pdfs/{filename}"
class TitreModifiePendantRendu(Exception):
    pass


def save_pdf_cache(histoire_id, revision, pdf_url, cover_url, palette_id):
    r = requests.post(
        f"{SUPABASE_URL}/rest/v1/rpc/mettre_a_jour_cache_livre",
        headers={**HEADERS, "Content-Type": "application/json"},
        json={"p_livre": histoire_id, "p_action": "rendu", "p_revision": revision,
              "p_pdf": pdf_url, "p_couverture": cover_url, "p_palette": palette_id},
    )
    r.raise_for_status()
    if r.json() is not True:
        raise TitreModifiePendantRendu()

# ── Helpers ───────────────────────────────────────────────────────────────────
def _prenom_affiche(valeur):
    if not valeur:
        return None
    valeur = valeur.strip()
    if not valeur:
        return None
    out, debut_mot = [], True
    for ch in valeur:
        if debut_mot and ch.isalpha():
            out.append(ch.upper())
            debut_mot = False
        else:
            out.append(ch)
        if ch in (" ", "-"):
            debut_mot = True
    return "".join(out)
def wrap_text(c, text, font, size, max_width):
    # Respecte les retours a la ligne explicites (\n) : chaque ligne du texte
    # est coupee separement, les lignes vides sont ignorees.
    if "\n" in (text or ""):
        out = []
        for part in text.split("\n"):
            if part.strip():
                out.extend(wrap_text(c, part.strip(), font, size, max_width))
        return out
    words = text.split()
    lines, current = [], ""
    for word in words:
        test = (current + " " + word).strip()
        if c.stringWidth(test, font, size) <= max_width:
            current = test
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines
def draw_tracked(c, text, font, size, color, center_x, y, tracking):
    c.setFillColor(HexColor(color))
    c.setFont(font, size)
    widths = [c.stringWidth(ch, font, size) for ch in text]
    total = sum(widths) + tracking * (len(text) - 1)
    x = center_x - total / 2
    for ch, w in zip(text, widths):
        c.drawString(x, y, ch)
        x += w + tracking
# Géométrie vectorielle des SVG de référence du kit Piklo (brand/).
# Les deux variantes du mot-symbole partagent les mêmes tracés.
_PIKLO_WORDMARK_RATIO = 852 / 417
_PIKLO_LETTERS = (
    "M253 391Q253 371 275 365C306 354 337 351 362 353C420 354 455 393 455 447C455 504 419 548 356 549H320V603Q320 628 286 628Q252 628 252 604Z M319 411V493H340C372 493 387 479 387 451C387 422 370 409 343 409Q329 409 319 411Z",
    "M505 358C520 351 538 354 550 364Q563 375 554 394C535 433 523 489 529 537C531 558 536 575 547 576Q559 576 560 594C563 617 546 628 522 628C493 629 476 609 469 574C455 504 477 394 505 358Z",
    "M576 387Q576 354 615 354Q639 354 640 382V501L686 445Q699 430 717 431Q733 432 744 446Q752 458 742 470L692 520L751 589Q761 603 747 616Q721 639 699 619L649 558L639 573V604Q639 628 607 628Q577 628 576 604Z",
    "M769 390Q769 355 801 354Q834 354 834 377V542Q834 576 843 576Q855 574 858 593C863 618 840 629 814 629Q770 628 769 583Z",
    "M960 428C1017 428 1062 471 1062 529C1062 584 1018 629 960 629C902 629 859 584 859 529C859 471 903 428 960 428Z M960 482C936 482 922 502 922 529C922 555 937 575 960 575C983 575 998 555 998 529C998 502 983 482 960 482Z",
)
_PIKLO_BOOK_STROKE = "M537 253L542 247Q561 257 572 283 M577 286Q599 269 623 272L617 283"
_PIKLO_BOOK_FILL = "M500 301L522 253Q530 253 546 265Q563 276 574 291Q600 282 622 282Q628 282 631 286L599 326Q568 323 554 332Q546 336 539 327Q527 313 500 301Z"
_PIKLO_ICON_LETTER = "M48 51C52 48 61 50 64 54C67 58 63 62 61 68C57 77 56 88 59 93C61 95 65 94 65 99C65 104 61 106 54 106C44 106 40 99 39 88C38 76 42 56 48 51Z M23 18Q34 17 43 21Q50 23 54 27Q62 22 73 20Q82 19 91 21L83 41Q74 40 65 43Q58 45 54 47Q49 44 41 43Q34 41 29 41Z"
_PIKLO_ICON_STROKE = "M54 28V37"


@lru_cache(maxsize=16)
def _piklo_svg_path(data, fill, stroke=None, stroke_width=0, even_odd=False):
    return SvgPath(data, fillColor=HexColor(fill) if fill else None,
                   strokeColor=HexColor(stroke) if stroke else None,
                   strokeWidth=stroke_width, strokeLineCap=1, strokeLineJoin=1,
                   fillMode=0 if even_odd else 1)


def draw_piklo_wordmark(c, x, y, height, on_dark=False):
    """Place le mot-symbole à (x, y), coin inférieur gauche de son viewBox."""
    main, accent = ("#FFF6E8", "#EFBD9C") if on_dark else ("#B9502B", "#38291F")
    c.saveState()
    try:
        c.translate(x, y + height)
        c.scale(height / 417, -height / 417)
        c.translate(-230, -231)
        letters = Group(*(_piklo_svg_path(data, accent if i == 1 else main, even_odd=True)
                          for i, data in enumerate(_PIKLO_LETTERS)))
        book = Group(_piklo_svg_path(_PIKLO_BOOK_STROKE, None, accent, 4.5),
                     _piklo_svg_path(_PIKLO_BOOK_FILL, accent))
        book.translate(-15, -1)
        letters.add(book)
        renderPDF.draw(Drawing(852, 417, letters), c, 0, 0)
    finally:
        c.restoreState()


def draw_piklo_icon(c, x, y, size):
    """Place l'icône carrée i-livre dans le médaillon intérieur."""
    c.saveState()
    try:
        c.translate(x, y + size)
        c.scale(size / 114, -size / 114)
        background = "#B94F2C"
        c.setFillColor(HexColor(background))
        c.roundRect(0, 0, 114, 114, 20.3, fill=1, stroke=0)
        glyph = Group(_piklo_svg_path(_PIKLO_ICON_LETTER, "#FFF4E2"),
                      _piklo_svg_path(_PIKLO_ICON_STROKE, None, background, 3.7))
        glyph.translate(2, -3)
        renderPDF.draw(Drawing(114, 114, glyph), c, 0, 0)
    finally:
        c.restoreState()


def draw_check(c, cx, cy, r, color=C_ORANGE):
    """Pastille ronde avec une coche blanche, centree sur (cx, cy)."""
    c.setFillColor(HexColor(color))
    c.circle(cx, cy, r, fill=1, stroke=0)
    c.setStrokeColor(HexColor(C_CREME))
    c.setLineWidth(r * 0.32)
    c.setLineCap(1)
    c.setLineJoin(1)
    p = c.beginPath()
    p.moveTo(cx - r * 0.42, cy + r * 0.02)
    p.lineTo(cx - r * 0.10, cy - r * 0.34)
    p.lineTo(cx + r * 0.46, cy + r * 0.34)
    c.drawPath(p, stroke=1, fill=0)
def _prepare_image(content, path):
    img = PILImage.open(io.BytesIO(content)).convert("RGB")
    w, h = img.size
    if w != h:
        cote = min(w, h)
        left = (w - cote) // 2
        top  = (h - cote) // 2
        img  = img.crop((left, top, left + cote, top + cote))
    if img.size[0] < TARGET_PX:
        img = img.resize((TARGET_PX, TARGET_PX), PILImage.LANCZOS)
    img.save(path, format="JPEG", quality=95, dpi=(300, 300))
def _page_image_source(histoire_id, page):
    """Select the current object in our own image bucket, never a remote host."""
    livre = str(UUID(str(histoire_id)))
    scene = str(UUID(str(page["id"])))
    value = page.get("image_url")
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("Image source non reconnue.")
    source = urlsplit(value)
    if source.scheme != "https" or not source.hostname or source.username is not None or source.password is not None:
        raise ValueError("Image source non reconnue.")
    racine = "/storage/v1/object/public/images/"
    prefix = racine + livre + "/"
    if source.path == racine + scene + ".png":
        # Legacy storage used the unique page ID at the bucket root.
        # The REST page list above is already filtered by the requested book.
        prefix, objet = racine, scene + ".png"
    elif source.path.startswith(prefix):
        objet = source.path[len(prefix):]
        # Le nom de l'objet n'est pas impose : des livres anciens stockent leur
        # image sous un nom de scene ou sous un identifiant qui n'est pas celui
        # de la page (constate sur 4 livres, dont deux avec commande payee).
        # On exige seulement un fichier unique, directement dans le dossier du
        # livre, avec une extension d'image connue : aucun sous-dossier, aucune
        # traversee de chemin. Le contenu de l'image n'est pas en cause.
        if not re.fullmatch(
            r"(?!.*\.\.)[A-Za-z0-9][A-Za-z0-9._-]{0,180}\.(?:png|jpg|jpeg|webp)",
            objet,
        ):
            raise ValueError("Image source hors de la page.")
    else:
        raise ValueError("Image source hors stockage du livre.")
    # The database may contain a branded alias for the same storage. Use the
    # configured trusted origin, not the host read from the database. Keep only
    # the known cache version parameter, never forward arbitrary query values.
    versions = parse_qs(source.query, max_num_fields=12).get("v", [])
    suffix = ""
    if len(versions) == 1 and re.fullmatch(r"[A-Za-z0-9T:+. -]{1,64}", versions[0]):
        suffix = "?" + urlencode({"v": versions[0]})
    return SUPABASE_URL.rstrip("/") + prefix + objet + suffix


def _download_image(url, path):
    # A redirect or missing current object must stop rendering, not fall back
    # silently to an old asset. No auth header is sent for public objects.
    r = requests.get(url, timeout=30, allow_redirects=False)
    if 300 <= r.status_code < 400:
        raise ValueError("Redirection inattendue pour une image du livre.")
    r.raise_for_status()
    _prepare_image(r.content, path)
def _draw_placeholder(c, x, y, w, h, color=C_ORANGE):
    c.setFillColor(HexColor(color))
    c.rect(x, y, w, h, fill=1, stroke=0)
def _start_interior(c):
    """A appeler en debut de chaque page interieure : recentre la composition
    (pensee en 200 mm) dans la page physique de 206 mm en la decalant du bleed.
    showPage() reinitialise la matrice, donc le translate ne fuit pas."""
    c.translate(BLEED, BLEED)
def _bg(c, color):
    """Fond pleine page qui deborde dans le fond perdu (couvre tout le 206 mm).
    A appeler apres _start_interior."""
    c.setFillColor(HexColor(color))
    c.rect(-BLEED, -BLEED, PAGE + 2 * BLEED, PAGE + 2 * BLEED, fill=1, stroke=0)
def draw_titre_editorial(c, surtitre, titre, y_surtitre, titre_size=24,
                         titre_color=C_BRUN):
    """En-tete commun aux pages editoriales : surtitre dore encadre de deux
    petits traits, titre Quicksand centre, petit trait orange dessous.
    Retourne le y de la base du titre (sous le trait orange)."""
    cx = PAGE / 2
    # Surtitre en interlettrage dore
    c.setFont(F_BODY_B, 9)
    tracking = 3.0
    widths = [c.stringWidth(ch, F_BODY_B, 9) for ch in surtitre]
    total = sum(widths) + tracking * (len(surtitre) - 1)
    # Traits lateraux
    trait_len = 8 * mm
    trait_gap = 5 * mm
    c.setStrokeColor(HexColor(C_SURTITRE))
    c.setLineWidth(0.8)
    c.line(cx - total / 2 - trait_gap - trait_len, y_surtitre + 2,
           cx - total / 2 - trait_gap, y_surtitre + 2)
    c.line(cx + total / 2 + trait_gap, y_surtitre + 2,
           cx + total / 2 + trait_gap + trait_len, y_surtitre + 2)
    # Texte du surtitre
    c.setFillColor(HexColor(C_SURTITRE))
    x = cx - total / 2
    for ch, w in zip(surtitre, widths):
        c.drawString(x, y_surtitre, ch)
        x += w + tracking
    # Titre
    max_w = PAGE - 2 * (SAFE + 8*mm)
    t_lines = wrap_text(c, titre, F_TITLE, titre_size, max_w)
    while len(t_lines) > 2 and titre_size > 16:
        titre_size -= 2
        t_lines = wrap_text(c, titre, F_TITLE, titre_size, max_w)
    c.setFillColor(HexColor(titre_color))
    c.setFont(F_TITLE, titre_size)
    ty = y_surtitre - 12*mm
    for line in t_lines:
        lw = c.stringWidth(line, F_TITLE, titre_size)
        c.drawString(cx - lw / 2, ty, line)
        ty -= titre_size * 1.2
    # Trait orange court
    bar_w = 12 * mm
    c.setFillColor(HexColor(C_ORANGE))
    c.roundRect(cx - bar_w / 2, ty - 1*mm, bar_w, 1.2*mm, 0.6*mm, fill=1, stroke=0)
    return ty - 6*mm
# ── Pages interieures ─────────────────────────────────────────────────────────
def draw_endpaper(c):
    _start_interior(c)
    _bg(c, C_CREME)
    c.showPage()
def draw_faux_titre(c, titre):
    _start_interior(c)
    cx = PAGE / 2
    _bg(c, C_CREME)
    bar_w = 14 * mm
    c.setFillColor(HexColor(C_ORANGE))
    c.roundRect(cx - bar_w / 2, PAGE - 52*mm, bar_w, 1.2*mm, 0.6*mm, fill=1, stroke=0)
    logo_h = 16 * mm
    draw_piklo_wordmark(c, cx - logo_h * _PIKLO_WORDMARK_RATIO / 2, PAGE - 46*mm, logo_h)
    title_size = 28
    max_w = PAGE - 2 * (SAFE + 10*mm)
    tlines = wrap_text(c, titre, F_TITLE, title_size, max_w)
    while len(tlines) > 3 and title_size > 18:
        title_size -= 2
        tlines = wrap_text(c, titre, F_TITLE, title_size, max_w)
    c.setFillColor(HexColor(C_BRUN))
    c.setFont(F_TITLE, title_size)
    line_h = title_size * 1.2
    ty = PAGE / 2 + ((len(tlines) - 1) * line_h) / 2
    for line in tlines:
        lw = c.stringWidth(line, F_TITLE, title_size)
        c.drawString(cx - lw / 2, ty, line)
        ty -= line_h
    c.setFillColor(HexColor(C_ORANGE))
    c.roundRect(cx - bar_w / 2, SAFE + 18*mm, bar_w, 1.2*mm, 0.6*mm, fill=1, stroke=0)
    c.setFillColor(HexColor(C_GRIS))
    c.setFont(F_BODY, 9)
    site_w = c.stringWidth(BRAND_SITE, F_BODY, 9)
    c.drawString(cx - site_w / 2, SAFE + 12*mm, BRAND_SITE)
    c.showPage()
def draw_dedicace(c, dedicace_texte, prenom=None, L=None):
    L = L or LOCALE["fr"]
    _start_interior(c)
    cx = PAGE / 2
    _bg(c, C_CREME)
    texte = dedicace_texte.strip() if dedicace_texte else L["dedicace_defaut"]
    c.setFillColor(HexColor(C_ORANGE))
    c.setFont(F_TITLE, 48)
    c.drawString(SAFE + 4*mm, PAGE - 50*mm, "“")
    c.setFillColor(HexColor(C_BRUN))
    c.setFont(F_ITALIC, 15)
    available_w = PAGE - 2 * (SAFE + 10*mm)
    lines = wrap_text(c, texte, F_ITALIC, 15, available_w)
    line_h = 15 * 1.6
    total_h = len(lines) * line_h
    y = PAGE / 2 + total_h / 2
    for line in lines:
        lw = c.stringWidth(line, F_ITALIC, 15)
        c.drawString(cx - lw / 2, y, line)
        y -= line_h
    if prenom:
        c.setFillColor(HexColor(C_ORANGE))
        c.setFont(F_BODY_B, 12)
        pw = c.stringWidth(f"-- {prenom}", F_BODY_B, 12)
        c.drawString(cx - pw / 2, y - 8*mm, f"-- {prenom}")
    c.setFillColor(HexColor(C_ORANGE))
    c.setFont(F_TITLE, 48)
    c.drawString(PAGE - SAFE - 20*mm, SAFE + 28*mm, "”")
    c.showPage()
def draw_text_page(c, legende, bg_hex, fg_hex):
    _start_interior(c)
    _bg(c, bg_hex)
    texte = (legende or "").strip()
    if not texte:
        c.showPage()
        return

    c.setFillColor(HexColor(fg_hex))
    available_w = PAGE - 2 * TEXT_MARGIN_X
    # Hauteur utile : on garde des marges haut/bas pour ne jamais toucher le bord.
    marge_v = 24 * mm
    available_h = PAGE - 2 * marge_v

    # Taille adaptative : on garde 22 pt pour les textes courts (0-3 / 3-6) et on
    # reduit progressivement pour les textes longs (6-9), plancher 13 pt, afin
    # que le bloc tienne toujours dans la hauteur de la page.
    size = TEXT_SIZE
    min_size = 13
    while size > min_size:
        lines = wrap_text(c, texte, TEXT_FONT, size, available_w)
        line_height = size * 1.8
        cap = size * 0.70
        block_h = (len(lines) - 1) * line_height + cap
        if block_h <= available_h:
            break
        size -= 1

    # Metriques finales (taille retenue) + centrage vertical.
    lines = wrap_text(c, texte, TEXT_FONT, size, available_w)
    line_height = size * 1.8
    cap = size * 0.70
    block_h = (len(lines) - 1) * line_height + cap
    first_baseline = PAGE / 2 + block_h / 2 - cap

    c.setFont(TEXT_FONT, size)
    for i, line in enumerate(lines):
        y = first_baseline - i * line_height
        text_w = c.stringWidth(line, TEXT_FONT, size)
        x = (PAGE - text_w) / 2
        c.drawString(x, y, line)
    c.showPage()
def draw_image_page(c, img_path):
    _start_interior(c)
    _bg(c, "#F5F5F5")
    # L'illustration deborde jusqu'au bord physique (206 mm) pour le fond perdu
    c.drawImage(img_path, -BLEED, -BLEED,
                width=PAGE + 2 * BLEED, height=PAGE + 2 * BLEED,
                preserveAspectRatio=False)
    c.showPage()
def draw_pourquoi_sur_mesure(c, reassurance, prenom, L=None):
    """Page 28 : 'Sur mesure / Pourquoi c'est parfait pour [prenom] ?'
    Liste les raisons de reassurance.pourquoi, chacune avec une coche."""
    L = L or LOCALE["fr"]
    _start_interior(c)
    cx = PAGE / 2
    _bg(c, C_CREME)
    # En-tete commun
    prenom_txt = prenom or L["enfant_vous"]
    titre_q = L["pourquoi_titre"].format(prenom=prenom_txt)
    ty = draw_titre_editorial(c, L["pourquoi_surtitre"], titre_q, PAGE - 32*mm,
                              titre_size=22)
    # Liste des raisons
    raisons = (reassurance or {}).get("pourquoi") or []
    if not isinstance(raisons, list):
        raisons = []
    raisons = [str(x).strip() for x in raisons if str(x).strip()]
    if raisons:
        # Marges du bloc liste
        list_left  = SAFE + 14*mm
        list_right = PAGE - SAFE - 12*mm
        check_r    = 3.0*mm
        text_x     = list_left + check_r * 2 + 4*mm
        text_w     = list_right - text_x
        line_h     = 13 * 1.5
        item_gap   = 7*mm
        body_size  = 13
        # Hauteur totale pour centrer verticalement le bloc dans l'espace dispo
        total_h = 0
        wrapped = []
        for r in raisons:
            wl = wrap_text(c, r, F_BODY, body_size, text_w)
            wrapped.append(wl)
            total_h += len(wl) * line_h + item_gap
        total_h -= item_gap
        zone_top = ty - 8*mm
        zone_bot = SAFE + 18*mm
        zone_h = zone_top - zone_bot
        y = zone_top - max(0, (zone_h - total_h) / 2)
        for wl in wrapped:
            block_h = len(wl) * line_h
            # Coche alignee sur la premiere ligne
            check_cy = y - body_size * 0.30
            draw_check(c, list_left + check_r, check_cy, check_r)
            # Texte
            c.setFillColor(HexColor("#5A5048"))
            c.setFont(F_BODY, body_size)
            ly = y
            for wline in wl:
                c.drawString(text_x, ly, wline)
                ly -= line_h
            y -= block_h + item_gap
    c.showPage()
def _make_book_cover(img_content, out_w=300, out_h=380):
    SPINE_COLOR = (210, 119, 75)
    SPINE_W = int(out_w * 0.06)
    pad = 16
    src = PILImage.open(io.BytesIO(img_content)).convert("RGBA")
    canvas_img = PILImage.new("RGBA", (out_w + pad, out_h + pad), (0, 0, 0, 0))
    shadow = PILImage.new("RGBA", (out_w - SPINE_W + 4, out_h - 8), (0, 0, 0, 70))
    shadow = shadow.filter(PILFilter.GaussianBlur(6))
    canvas_img.paste(shadow, (SPINE_W + 6, 10), shadow)
    spine = PILImage.new("RGBA", (SPINE_W, out_h - 8), (*SPINE_COLOR, 255))
    draw_spine = PILDraw.Draw(spine)
    for x in range(SPINE_W):
        factor = x / SPINE_W
        col = tuple(max(0, int(ch * (0.7 + 0.3 * factor))) for ch in SPINE_COLOR)
        draw_spine.line([(x, 0), (x, out_h - 8)], fill=(*col, 255))
    canvas_img.paste(spine, (0, 4), spine)
    page_w = out_w - SPINE_W
    page_h = out_h - 8
    page_img = src.resize((page_w, page_h), PILImage.LANCZOS)
    vignette = PILImage.new("RGBA", (page_w, page_h), (0, 0, 0, 0))
    vdraw = PILDraw.Draw(vignette)
    for i in range(10):
        alpha = int(25 * (1 - i / 10))
        vdraw.rectangle([i, i, page_w - i - 1, page_h - i - 1],
                        outline=(0, 0, 0, alpha))
    page_combined = PILImage.alpha_composite(page_img, vignette)
    canvas_img.paste(page_combined, (SPINE_W, 4), page_combined)
    reflet_h = int(page_h * 0.12)
    reflet = PILImage.new("RGBA", (page_w, reflet_h), (0, 0, 0, 0))
    rdraw = PILDraw.Draw(reflet)
    for y in range(reflet_h):
        alpha = int(20 * (1 - y / reflet_h))
        rdraw.line([(0, y), (page_w, y)], fill=(255, 255, 255, alpha))
    canvas_img.paste(reflet, (SPINE_W, 4), reflet)
    return canvas_img
def _vignette_arrondie(img_content, target_px=600, radius_ratio=0.07,
                       shadow_blur=18, shadow_alpha=90, shadow_offset=10):
    """Prend une couverture finie et renvoie une image RGBA avec coins
    arrondis et ombre portee douce, prete a etre posee sur le fond brun."""
    src = PILImage.open(io.BytesIO(img_content)).convert("RGB")
    w, h = src.size
    # Normaliser la largeur a target_px en gardant le ratio
    new_w = target_px
    new_h = int(round(h * (target_px / w)))
    src = src.resize((new_w, new_h), PILImage.LANCZOS).convert("RGBA")
    radius = int(min(new_w, new_h) * radius_ratio)
    # Masque arrondi
    mask = PILImage.new("L", (new_w, new_h), 0)
    mdraw = PILDraw.Draw(mask)
    mdraw.rounded_rectangle([0, 0, new_w - 1, new_h - 1], radius=radius, fill=255)
    src.putalpha(mask)
    # Canvas avec marge pour l'ombre
    pad = shadow_blur * 2 + shadow_offset
    canvas_img = PILImage.new("RGBA", (new_w + pad * 2, new_h + pad * 2), (0, 0, 0, 0))
    # Ombre : silhouette arrondie floutee
    shadow = PILImage.new("RGBA", canvas_img.size, (0, 0, 0, 0))
    sdraw = PILDraw.Draw(shadow)
    sx0 = pad + shadow_offset // 2
    sy0 = pad + shadow_offset
    sdraw.rounded_rectangle(
        [sx0, sy0, sx0 + new_w, sy0 + new_h],
        radius=radius, fill=(20, 12, 6, shadow_alpha)
    )
    shadow = shadow.filter(PILFilter.GaussianBlur(shadow_blur))
    canvas_img = PILImage.alpha_composite(canvas_img, shadow)
    # Image par-dessus
    canvas_img.alpha_composite(src, (pad, pad))
    return canvas_img, pad, new_w, new_h
def draw_marketing(c, tmp_dir, L=None):
    L = L or LOCALE["fr"]
    _start_interior(c)
    cx = PAGE / 2
    _bg(c, C_BRUN)
    # ── En-tete ────────────────────────────────────────────────────────────
    draw_tracked(c, L["mktg_surtitre"], F_BODY_B, 8, C_SURTITRE,
                 cx, PAGE - 28*mm, 2.5)
    c.setFillColor(HexColor(C_CREME))
    c.setFont(F_TITLE, 22)
    titre_w = c.stringWidth(L["mktg_titre"], F_TITLE, 22)
    c.drawString(cx - titre_w / 2, PAGE - 42*mm, L["mktg_titre"])
    # ── Trois vignettes arrondies avec ombre ──────────────────────────────────
    vignette_w = 52 * mm
    gap = 5 * mm
    total_w = 3 * vignette_w + 2 * gap
    start_x = cx - total_w / 2
    y_top = PAGE - 58*mm   # haut des vignettes
    for i, univers in enumerate(UNIVERS_MARKETING):
        x = start_x + i * (vignette_w + gap)
        if univers["url"]:
            try:
                r = requests.get(univers["url"], timeout=20)
                r.raise_for_status()
                vig, pad, vw_px, vh_px = _vignette_arrondie(r.content)
                book_path = os.path.join(tmp_dir, f"mktg_{i}.png")
                vig.save(book_path, format="PNG")
                # Echelle : la largeur visible de l'image = vignette_w
                scale = vignette_w / vw_px
                full_w = vig.size[0] * scale
                full_h = vig.size[1] * scale
                pad_pt = pad * scale
                # On positionne pour que le coin haut-gauche de l'IMAGE
                # (hors padding ombre) tombe a (x, y_top - hauteur image)
                draw_h_img = vh_px * scale
                img_x = x - pad_pt
                img_y = (y_top - draw_h_img) - pad_pt
                c.drawImage(book_path, img_x, img_y,
                            width=full_w, height=full_h,
                            preserveAspectRatio=False, mask='auto')
            except Exception:
                draw_h = vignette_w
                _draw_placeholder(c, x, y_top - draw_h, vignette_w, draw_h)
        else:
            draw_h = vignette_w
            _draw_placeholder(c, x, y_top - draw_h, vignette_w, draw_h)
    # ── Encart CTA en bas ─────────────────────────────────────────────────────
    card_x = SAFE + 2*mm
    card_w = PAGE - 2 * (SAFE + 2*mm)
    card_h = 56*mm
    card_y = SAFE + 8*mm
    card_r = 6*mm
    c.setFillColor(HexColor(C_CREME))
    c.roundRect(card_x, card_y, card_w, card_h, card_r, fill=1, stroke=0)
    # QR a droite, dans un petit cadre
    qr = qrcode.make(f"https://{BRAND_SITE}")
    qr_path = os.path.join(tmp_dir, "qr.png")
    qr.save(qr_path)
    qr_size = 30*mm
    qr_pad = 4*mm
    qr_box = qr_size + 2 * qr_pad
    qr_box_x = card_x + card_w - qr_box - 10*mm
    qr_box_y = card_y + (card_h - qr_box) / 2
    c.setFillColor(HexColor("#FFFFFF"))
    c.setStrokeColor(HexColor("#E7D9C6"))
    c.setLineWidth(0.8)
    c.roundRect(qr_box_x, qr_box_y, qr_box, qr_box, 3*mm, fill=1, stroke=1)
    c.drawImage(qr_path, qr_box_x + qr_pad, qr_box_y + qr_pad,
                width=qr_size, height=qr_size)
    # Texte a gauche
    txt_x = card_x + 12*mm
    # Surtitre aligne a gauche (tracking manuel depuis txt_x)
    c.setFillColor(HexColor(C_ORANGE))
    c.setFont(F_BODY_B, 8)
    _sx = txt_x
    for ch in L["mktg_cta_surtitre"]:
        c.drawString(_sx, card_y + card_h - 16*mm, ch)
        _sx += c.stringWidth(ch, F_BODY_B, 8) + 1.6
    c.setFillColor(HexColor(C_BRUN))
    titre_cta = L["mktg_cta_titre"]
    cta_size = 16
    max_cta_w = (qr_box_x - 6*mm) - txt_x
    cta_lines = wrap_text(c, titre_cta, F_TITLE, cta_size, max_cta_w)
    while len(cta_lines) > 2 and cta_size > 12:
        cta_size -= 1
        cta_lines = wrap_text(c, titre_cta, F_TITLE, cta_size, max_cta_w)
    c.setFont(F_TITLE, cta_size)
    cy = card_y + card_h - 24*mm
    for line in cta_lines:
        c.drawString(txt_x, cy, line)
        cy -= cta_size * 1.2
    c.setFillColor(HexColor("#7C7064"))
    c.setFont(F_BODY, 10)
    sub = L["mktg_cta_sub"]
    sub_lines = wrap_text(c, sub, F_BODY, 10, max_cta_w)
    cy -= 2*mm
    for line in sub_lines:
        c.drawString(txt_x, cy, line)
        cy -= 10 * 1.4
    c.setFillColor(HexColor(C_ORANGE))
    c.setFont(F_BODY_B, 10)
    c.drawString(qr_box_x + (qr_box - c.stringWidth(BRAND_SITE, F_BODY_B, 10)) / 2,
                 qr_box_y - 6*mm, BRAND_SITE)
    c.showPage()
def draw_benefices(c, reassurance, prenom, L=None):
    """Page 30 : 'Ce que cette histoire apporte' - 3 benefices (titre + texte)."""
    L = L or LOCALE["fr"]
    _start_interior(c)
    cx = PAGE / 2
    _bg(c, C_CREME)
    # En-tete commun
    ty = draw_titre_editorial(c, L["benefices_surtitre"],
                              L["benefices_titre"], PAGE - 32*mm,
                              titre_size=22)
    # Liste des benefices
    benefices = (reassurance or {}).get("benefices") or []
    if not isinstance(benefices, list):
        benefices = []
    bloc_left  = SAFE + 12*mm
    bloc_right = PAGE - SAFE - 12*mm
    text_w     = bloc_right - bloc_left
    titre_size = 14
    body_size  = 12
    body_lh    = body_size * 1.5
    item_gap   = 9*mm
    # Mesure pour centrage vertical
    wrapped = []
    total_h = 0
    for b in benefices:
        b_titre = (b.get("titre") or "").strip()
        b_texte = (b.get("texte") or "").strip()
        tl = wrap_text(c, b_texte, F_BODY, body_size, text_w)
        wrapped.append((b_titre, tl))
        total_h += titre_size * 1.3 + len(tl) * body_lh + item_gap
    total_h -= item_gap
    zone_top = ty - 12*mm
    zone_bot = SAFE + 16*mm
    zone_h = zone_top - zone_bot
    y = zone_top - max(0, (zone_h - total_h) / 2)
    for b_titre, tl in wrapped:
        if b_titre:
            c.setFillColor(HexColor(C_ORANGE))
            c.setFont(F_TITLE, titre_size)
            c.drawString(bloc_left, y, b_titre)
            y -= titre_size * 1.3
        c.setFillColor(HexColor("#5A5048"))
        c.setFont(F_BODY, body_size)
        for wline in tl:
            c.drawString(bloc_left, y, wline)
            y -= body_lh
        y -= item_gap
    # Footer
    foot_top = SAFE + 24*mm
    c.setStrokeColor(HexColor("#EADFD0"))
    c.setLineWidth(0.7)
    c.line(SAFE + 4*mm, foot_top, PAGE - SAFE - 4*mm, foot_top)
    foot_x = SAFE + 4*mm
    c.setFillColor(HexColor(C_ORANGE))
    c.setFont(F_BODY_B, 11)
    c.drawString(foot_x, foot_top - 8*mm, BRAND_SITE)
    c.setFillColor(HexColor(C_GRIS))
    c.setFont(F_BODY, 8.5)
    c.drawString(foot_x, foot_top - 14*mm, L["footer_edition"])
    c.setFont(F_BODY, 8)
    c.drawString(foot_x, foot_top - 19*mm, L["footer_ia"])
    c.showPage()
def draw_a_propos(c, L=None):
    """Page debut : l'histoire de Piklo (mot du fondateur)."""
    L = L or LOCALE["fr"]
    _start_interior(c)
    cx = PAGE / 2
    _bg(c, C_CREME)
    # En-tete commun
    ty = draw_titre_editorial(c, L["apropos_surtitre"],
                              L["apropos_titre"], PAGE - 30*mm,
                              titre_size=26)
    body_x = SAFE + 12*mm
    body_w = PAGE - 2 * (SAFE + 12*mm)
    body_size = 13
    body_lh = body_size * 1.55
    y = ty - 14*mm
    def _para(segments, size, lh, italic=False, color_all=None,
              x_start=None, w_max=None):
        nonlocal y
        font_reg = F_ITALIC if italic else F_BODY
        font_bold = F_BODY_B
        bx = x_start if x_start is not None else body_x
        bw = w_max if w_max is not None else body_w
        words = []
        for txt, bold in segments:
            for w in txt.split(" "):
                if w:
                    words.append((w, bold))
        space_w = c.stringWidth(" ", font_reg, size)
        lines_acc, cur, cur_w = [], [], 0
        for w, bold in words:
            f = font_bold if bold else font_reg
            ww = c.stringWidth(w, f, size)
            add = ww + (space_w if cur else 0)
            if cur_w + add <= bw:
                cur.append((w, bold)); cur_w += add
            else:
                lines_acc.append(cur); cur = [(w, bold)]; cur_w = ww
        if cur:
            lines_acc.append(cur)
        for ln in lines_acc:
            x = bx
            for w, b in ln:
                f = font_bold if b else font_reg
                col = color_all if color_all else ("#38302A" if b else "#5A5048")
                c.setFillColor(HexColor(col))
                c.setFont(f, size)
                c.drawString(x, y, w)
                x += c.stringWidth(w, f, size) + space_w
            y -= lh
    # Paragraphe 1
    _para(L["apropos_p1"], body_size, body_lh)
    # Citation : bloc avec barre verticale orange a gauche
    y -= 7*mm
    quote = L["apropos_quote"]
    quote_x = body_x + 6*mm
    quote_w = body_w - 6*mm
    q_size = 14
    q_lines = wrap_text(c, quote, F_ITALIC, q_size, quote_w)
    q_top = y + q_size * 0.5
    q_h = len(q_lines) * q_size * 1.5
    # Barre verticale
    c.setFillColor(HexColor(C_ORANGE))
    c.rect(body_x, y - q_h + q_size * 1.5 - 2*mm, 1.4, q_h, fill=1, stroke=0)
    c.setFillColor(HexColor(C_ORANGE))
    c.setFont(F_ITALIC, q_size)
    for line in q_lines:
        c.drawString(quote_x, y, line)
        y -= q_size * 1.5
    # Paragraphe 2
    y -= 4*mm
    _para(L["apropos_p2"], body_size, body_lh)
    # Paragraphe 3
    y -= 4*mm
    _para(L["apropos_p3"], body_size, body_lh)
    # Signature : filet + medaillon Piklo + nom, place sous le dernier paragraphe
    y -= 10*mm
    c.setStrokeColor(HexColor("#EADFD0"))
    c.setLineWidth(0.7)
    c.line(SAFE + 30*mm, y, PAGE - SAFE - 30*mm, y)
    y -= 9*mm
    # Medaillon Piklo centre
    box = 11*mm
    draw_piklo_icon(c, cx - box/2, y - box, box)
    y -= box + 9*mm
    # Nom
    c.setFillColor(HexColor(C_BRUN))
    c.setFont(F_TITLE, 15)
    nom = "Marouan"
    c.drawString(cx - c.stringWidth(nom, F_TITLE, 15)/2, y, nom)
    y -= 6*mm
    c.setFillColor(HexColor(C_GRIS))
    c.setFont(F_BODY, 10)
    role = L["apropos_role"]
    c.drawString(cx - c.stringWidth(role, F_BODY, 10)/2, y, role)
    c.showPage()
def draw_souvenir(c, prenom=None, L=None):
    """Page fin : 'Le souvenir de cette lecture' a completer a la main."""
    L = L or LOCALE["fr"]
    _start_interior(c)
    cx = PAGE / 2
    _bg(c, C_CREME)
    prenom_txt = prenom or L["enfant_tu"]
    # En-tete commun (remonte pour liberer de la place en bas)
    ty = draw_titre_editorial(c, L["souvenir_surtitre"],
                              L["souvenir_titre"], PAGE - 22*mm,
                              titre_size=24)
    fx = SAFE + 12*mm
    fw = PAGE - 2 * (SAFE + 12*mm)
    label_size = 11
    line_color = "#D8C9B6"
    y = ty - 10*mm
    def _ligne(x, y_base, w):
        c.setStrokeColor(HexColor(line_color))
        c.setLineWidth(0.6)
        c.setDash(1, 2)
        c.line(x, y_base, x + w, y_base)
        c.setDash()
    def _label(txt, x, y_base):
        c.setFillColor(HexColor("#8A7E70"))
        c.setFont(F_BODY_B, label_size)
        c.drawString(x, y_base, txt)
        return c.stringWidth(txt, F_BODY_B, label_size)
    # Ligne 1 : date (gauche) + age (droite)
    half = (fw - 8*mm) / 2
    _label(L["souvenir_date"], fx, y)
    _ligne(fx, y - 7*mm, half)
    age_x = fx + half + 8*mm
    lab_age = _label(L["souvenir_age"].format(prenom=prenom_txt), age_x, y)
    _ligne(age_x, y - 7*mm, half - 12*mm)
    c.setFillColor(HexColor("#8A7E70"))
    c.setFont(F_BODY_B, label_size)
    c.drawString(age_x + half - 10*mm, y - 7*mm, L["souvenir_ans"])
    # Ligne 2 : lu par
    y -= 18*mm
    _label(L["souvenir_lupar"], fx, y)
    _ligne(fx, y - 7*mm, fw)
    # Bloc passage prefere (2 lignes)
    y -= 18*mm
    _label(L["souvenir_passage"], fx, y)
    y -= 10*mm
    _ligne(fx, y, fw)
    y -= 9*mm
    _ligne(fx, y, fw)
    # Bloc petit mot : encadre creme arrondi, 4 lignes
    y -= 12*mm
    box_top = y
    box_bot = SAFE + 12*mm
    box_h = box_top - box_bot
    c.setFillColor(HexColor("#F6ECDD"))
    c.roundRect(fx, box_bot, fw, box_h, 4*mm, fill=1, stroke=0)
    c.setFillColor(HexColor(C_ORANGE))
    c.setFont(F_BODY_B, label_size)
    c.drawString(fx + 6*mm, box_top - 11*mm, L["souvenir_mot"])
    # 4 lignes reparties dans la hauteur restante du bloc
    first_line = box_top - 22*mm
    last_line = box_bot + 10*mm
    n_lines = 4
    step = (first_line - last_line) / (n_lines - 1)
    ly = first_line
    for _ in range(n_lines):
        _ligne(fx + 6*mm, ly, fw - 12*mm)
        ly -= step
    c.showPage()
# ── Wraparound couverture ─────────────────────────────────────────────────────
_DRAPEAUX_DIR = os.path.dirname(os.path.abspath(__file__))

@lru_cache(maxsize=1)
def _codes_drapeaux():
    with open(os.path.join(_DRAPEAUX_DIR, "drapeaux-pays.codes.json"), encoding="utf-8") as source:
        return frozenset(json.load(source))

@lru_cache(maxsize=1)
def _atlas_drapeaux():
    with PILImage.open(os.path.join(_DRAPEAUX_DIR, "drapeaux-pays.png")) as source:
        return source.convert("RGBA")

@lru_cache(maxsize=64)
def _image_drapeau(code):
    x, y = ((ord(char) - ord("a")) * dimension for char, dimension in zip(code, (80, 60)))
    return ImageReader(_atlas_drapeaux().crop((x, y, x + 80, y + 60)))

def draw_wraparound(c, titre, img_path_front, histoire=None, prenom=None, L=None):
    L = L or LOCALE["fr"]
    # Fond creme
    c.setFillColor(HexColor(C_CREME))
    c.rect(0, 0, WRAP_W, WRAP_H, fill=1, stroke=0)
    fx  = CONTENT_FRONT_X_MM * mm
    fy  = (246.0 - CONTENT_FRONT_Y_MM - CONTENT_FRONT_H_MM) * mm
    fw  = CONTENT_FRONT_W_MM * mm
    fh  = CONTENT_FRONT_H_MM * mm
    fcx = fx + fw / 2
    bx  = CONTENT_BACK_X_MM * mm
    by  = (246.0 - CONTENT_BACK_Y_MM - CONTENT_BACK_H_MM) * mm
    bw  = CONTENT_BACK_W_MM * mm
    bh  = CONTENT_BACK_H_MM * mm
    bcx = bx + bw / 2
    sx  = SPINE_X_MM * mm
    sy  = by
    sw  = SPINE_W_MM * mm
    sh  = bh
    # ── Couverture avant ──────────────────────────────────────────────────────
    if img_path_front and os.path.exists(img_path_front):
        c.drawImage(img_path_front, fx, fy, width=fw, height=fh,
                    preserveAspectRatio=False)
    else:
        _draw_placeholder(c, fx, fy, fw, fh)
    scrim_h = fh * 0.46
    bands = 60
    bh_band = scrim_h / bands
    for i in range(bands):
        frac = i / (bands - 1)
        alpha = 0.86 * (1 - frac) ** 1.6
        c.setFillColor(Color(28/255, 17/255, 9/255, alpha=alpha))
        c.rect(fx, fy + i * bh_band, fw, bh_band + 1.2, fill=1, stroke=0)
    top_h = fh * 0.18
    tbands = 30
    tbh = top_h / tbands
    for i in range(tbands):
        frac = i / (tbands - 1)
        alpha = 0.42 * (1 - frac) ** 1.6
        c.setFillColor(Color(34/255, 22/255, 12/255, alpha=alpha))
        c.rect(fx, fy + fh - (i+1) * tbh, fw, tbh + 1.2, fill=1, stroke=0)
    safe_f = SAFE * 0.6
    draw_piklo_wordmark(c, fx + safe_f, fy + fh - 22*mm, 14*mm, on_dark=True)
    draw_tracked(c, L["cover_surtitre"], F_BODY_B, 7, C_SURTITRE,
                 fcx, fy + 26*mm, 2.0)
    title_size = 28
    max_w = fw - 2 * safe_f
    contenu_titre = (histoire or {}).get("contenu") or {}
    flag_code = contenu_titre.get("cover_title_flag") if isinstance(contenu_titre, dict) else None
    title_has_flag = isinstance(flag_code, str) and flag_code in _codes_drapeaux()
    legacy_vector = flag_code in ("jp", "bj")
    ratio_drapeau = 1.5 if legacy_vector else 4 / 3
    def title_lines(size):
        lines = wrap_text(c, titre, F_TITLE, size, max_w)
        if not title_has_flag:
            return lines
        flag_space = size * (0.23 + 0.72 * ratio_drapeau)
        if not lines or c.stringWidth(lines[-1], F_TITLE, size) + flag_space <= max_w:
            return lines
        prefix, _, dernier = titre.strip().rpartition(" ")
        if not dernier or not prefix:
            return lines
        return wrap_text(c, prefix, F_TITLE, size, max_w) + [dernier]
    tlines = title_lines(title_size)
    while len(tlines) > 2 and title_size > 18:
        title_size -= 2
        tlines = title_lines(title_size)
    # Empêche les longs titres saisis sans espace de sortir de la couverture.
    longest = max((c.stringWidth(line, F_TITLE, title_size) +
                   (title_size * (0.23 + 0.72 * ratio_drapeau) if title_has_flag and i == len(tlines) - 1 else 0)
                   for i, line in enumerate(tlines)), default=0)
    if longest > max_w:
        title_size *= max_w / longest
        tlines = title_lines(title_size)
    c.setFillColor(HexColor(C_CREME))
    c.setFont(F_TITLE, title_size)
    line_h = title_size * 1.12
    ty = fy + 18*mm + (len(tlines) - 1) * line_h
    for index, line in enumerate(tlines):
        flag_suffix = title_has_flag and index == len(tlines) - 1
        lw = c.stringWidth(line, F_TITLE, title_size)
        h_flag = title_size * 0.72
        w_flag = h_flag * ratio_drapeau
        gap_flag = title_size * 0.23
        x = fcx - (lw + (gap_flag + w_flag if flag_suffix else 0)) / 2
        c.drawString(x, ty, line)
        if flag_suffix and flag_code == "jp":
            c.saveState()
            c.setFillColor(HexColor('#fffdfa'))
            c.setStrokeColor(HexColor('#ded9d0'))
            c.setLineWidth(0.4)
            c.rect(x + lw + gap_flag, ty, w_flag, h_flag, stroke=1, fill=1)
            c.setFillColor(HexColor('#bc002d'))
            c.circle(x + lw + gap_flag + w_flag/2, ty + h_flag/2, h_flag*0.3, stroke=0, fill=1)
            c.restoreState()
        elif flag_suffix and flag_code == "bj":
            p_x = x + lw + gap_flag
            c.saveState()
            c.setFillColor(HexColor('#008751'))
            c.rect(p_x, ty, w_flag * 0.4, h_flag, stroke=0, fill=1)
            c.setFillColor(HexColor('#fcd116'))
            c.rect(p_x + w_flag * 0.4, ty + h_flag / 2, w_flag * 0.6, h_flag / 2, stroke=0, fill=1)
            c.setFillColor(HexColor('#e8112d'))
            c.rect(p_x + w_flag * 0.4, ty, w_flag * 0.6, h_flag / 2, stroke=0, fill=1)
            c.restoreState()
        elif flag_suffix:
            c.drawImage(_image_drapeau(flag_code), x + lw + gap_flag, ty, width=w_flag, height=h_flag, mask="auto")
        ty -= line_h
    bar_w = 12 * mm
    c.setFillColor(HexColor(C_ORANGE))
    c.roundRect(fcx - bar_w/2, fy + 11*mm, bar_w, 1.0*mm, 0.5*mm, fill=1, stroke=0)
    # ── Quatrieme de couverture ───────────────────────────────────────────────
    c.setFillColor(HexColor(C_CREME))
    c.rect(bx, by, bw, bh, fill=1, stroke=0)
    logo_h_b = 20 * mm
    draw_piklo_wordmark(c, bcx - logo_h_b * _PIKLO_WORDMARK_RATIO / 2,
                       by + bh - 34*mm, logo_h_b)
    draw_tracked(c, L["cover_back_surtitre"], F_BODY_B, 10, C_SURTITRE, bcx, by + bh - 52*mm, 3.0)
    reassurance = (histoire.get("reassurance") or {}) if histoire else {}
    univers = reassurance.get("univers") or {}
    accroche = (univers.get("titre") or L["cover_accroche_defaut"]).strip()
    acc_size = 28
    max_w_b = bw - 2 * (SAFE + 6*mm)
    acc_lines = wrap_text(c, accroche, F_TITLE, acc_size, max_w_b)
    while len(acc_lines) > 2 and acc_size > 18:
        acc_size -= 2
        acc_lines = wrap_text(c, accroche, F_TITLE, acc_size, max_w_b)
    c.setFillColor(HexColor(C_BRUN))
    c.setFont(F_TITLE, acc_size)
    ay = by + bh - 68*mm
    for line in acc_lines:
        lw = c.stringWidth(line, F_TITLE, acc_size)
        c.drawString(bcx - lw / 2, ay, line)
        ay -= acc_size * 1.16
    univers_texte = univers.get("texte")
    if univers_texte:
        c.setFillColor(HexColor("#7C7064"))
        c.setFont(F_BODY, 13)
        para_lines = wrap_text(c, univers_texte.strip(), F_BODY, 13, max_w_b)
        py = ay - 5*mm
        for line in para_lines:
            lw = c.stringWidth(line, F_BODY, 13)
            c.drawString(bcx - lw / 2, py, line)
            py -= 13 * 1.55
    else:
        py = ay
    if prenom:
        mention = L["cover_mention"]
        msize = 12
        mi_w = c.stringWidth(mention, F_BODY_B, msize)
        mp_w = c.stringWidth(prenom, F_BODY_B, msize)
        dot_gap = 7 * mm
        total_w = mi_w + mp_w
        block_y = py - 12*mm
        start_x = bcx - total_w / 2
        c.setFillColor(HexColor(C_ORANGE))
        c.circle(start_x - dot_gap, block_y + msize * 0.32, 1.6, fill=1, stroke=0)
        c.setFillColor(HexColor("#8A7E70"))
        c.setFont(F_BODY_B, msize)
        c.drawString(start_x, block_y, mention)
        c.setFillColor(HexColor(C_ORANGE))
        c.drawString(start_x + mi_w, block_y, prenom)
        c.circle(start_x + total_w + dot_gap, block_y + msize * 0.32, 1.6, fill=1, stroke=0)
    foot_top_b = by + 26*mm
    c.setStrokeColor(HexColor("#EADFD0"))
    c.setLineWidth(0.7)
    c.line(bx + 6*mm, foot_top_b, bx + bw - 6*mm, foot_top_b)
    c.setFillColor(HexColor(C_ORANGE))
    c.setFont(F_BODY_B, 13)
    c.drawString(bx + 6*mm, foot_top_b - 9*mm, BRAND_SITE)
    c.setFillColor(HexColor(C_GRIS))
    c.setFont(F_BODY, 9)
    c.drawString(bx + 6*mm, foot_top_b - 15*mm, L["footer_edition"])
    c.setFont(F_BODY, 8.5)
    c.drawString(bx + 6*mm, foot_top_b - 20*mm, L["footer_ia_court"])
    c.setFillColor(HexColor(C_ORANGE))
    c.rect(sx, sy, sw, sh, fill=1, stroke=0)
    c.saveState()
    c.translate(sx + sw/2, sy + sh/2)
    c.rotate(90)
    c.setFillColor(HexColor(C_CREME))
    c.setFont(F_TITLE, 5)
    spine_txt = f"Piklo  -  {titre}"
    stw = c.stringWidth(spine_txt, F_TITLE, 5)
    c.drawString(-stw/2, -1.5, spine_txt)
    c.restoreState()
    c.showPage()
# ── Assemblage ────────────────────────────────────────────────────────────────
def assembler_pdf_gelato(histoire_id, palette_id=PALETTE_DEFAUT, histoire=None):
    if histoire is None:
        histoire = fetch_histoire(histoire_id)
    pages    = fetch_pages(histoire_id)
    titre    = histoire.get("titre", "Mon livre")
    # Langue d'habillage : histoire.contenu.langue (repli fr). Le contenu de
    # l'histoire est deja localise en amont.
    contenu_h = histoire.get("contenu") or {}
    langue    = contenu_h.get("langue", "fr")
    L         = _loc(langue)
    # Nombre de scenes dynamique : 12 (0-3 ans) ou 16 (3-6 ans), plafond de securite 24.
    pages_ok = [p for p in pages if p.get("image_url")][:24]
    if not pages_ok:
        raise ValueError("Aucune page avec image_url trouvee.")
    try:
        idx = int(palette_id)
    except (TypeError, ValueError):
        idx = PALETTE_DEFAUT
    if idx < 0 or idx >= len(PALETTE):
        idx = PALETTE_DEFAUT
    bg_hex, fg_hex = PALETTE[idx]
    prenom      = _prenom_affiche(histoire.get("personnage_principal"))
    dedicace    = histoire.get("dedicace")
    reassurance = histoire.get("reassurance") or {}
    with tempfile.TemporaryDirectory() as tmp:
        img_paths = {}
        for page in pages_ok:
            pid  = page["id"]
            path = os.path.join(tmp, f"{pid}.jpg")
            real_url = _page_image_source(histoire_id, page)
            _download_image(real_url, path)
            img_paths[pid] = path
        # PDF interieur
        interior_path = os.path.join(tmp, "interior.pdf")
        c = canvas.Canvas(interior_path, pagesize=(PAGE_FULL, PAGE_FULL))
        draw_endpaper(c)                                         # p.1
        draw_faux_titre(c, titre)                                # p.2
        draw_a_propos(c, L)                                      # p.3 (histoire de Piklo)
        draw_dedicace(c, dedicace, prenom, L)                    # p.4
        for page in pages_ok:                                    # p.5-28
            draw_text_page(c, page.get("legende", ""), bg_hex, fg_hex)
            draw_image_page(c, img_paths[page["id"]])
        draw_pourquoi_sur_mesure(c, reassurance, prenom, L)      # p.29
        draw_marketing(c, tmp, L)                                # p.30
        draw_benefices(c, reassurance, prenom, L)                # p.31
        draw_souvenir(c, prenom, L)                              # p.32 (rien qu'a nous)
        draw_endpaper(c)                                         # p.33
        draw_endpaper(c)                                         # p.34 (total = 34 reelles, Gelato voit 35)
        c.save()
        # PDF couverture wraparound
        cover_path = os.path.join(tmp, "cover.pdf")
        cc = canvas.Canvas(cover_path, pagesize=(WRAP_W, WRAP_H))
        draw_wraparound(cc, titre, img_paths[pages_ok[0]["id"]],
                        histoire=histoire, prenom=prenom, L=L)
        cc.save()
        with open(interior_path, "rb") as f:
            interior_bytes = f.read()
        with open(cover_path, "rb") as f:
            cover_bytes = f.read()
        revision = histoire.get("texte_revision") or 0
        cle_revision = f"_r{revision}" if revision else ""
        pdf_url   = upload_pdf(interior_bytes,
                               f"{histoire_id}_p{idx}{cle_revision}_interior.pdf")
        cover_url = upload_pdf(cover_bytes,
                               f"{histoire_id}_p{idx}{cle_revision}_cover.pdf")
    save_pdf_cache(histoire_id,
                   revision,
                   pdf_url, cover_url, idx)
    return pdf_url, cover_url, idx
# ── Routes ────────────────────────────────────────────────────────────────────
@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})
@app.route("/generate-pdf", methods=["POST"])
def generate_pdf():
    if API_SECRET:
        if request.headers.get("X-API-Secret", "") != API_SECRET:
            return jsonify({"error": "Unauthorized"}), 401
    data = request.get_json()
    if not data or "histoire_id" not in data:
        return jsonify({"error": "histoire_id requis"}), 400
    histoire_id = data["histoire_id"]
    palette_id  = data.get("palette_id", PALETTE_DEFAUT)
    force       = bool(data.get("force", False))
    try:
        wanted = int(palette_id)
    except (TypeError, ValueError):
        wanted = PALETTE_DEFAUT
    if wanted < 0 or wanted >= len(PALETTE):
        wanted = PALETTE_DEFAUT
    try:
        histoire = fetch_histoire(histoire_id)
        contenu  = histoire.get("contenu") or {}
        cached_pdf   = contenu.get("pdf_url")
        cached_cover = contenu.get("cover_url")
        cached_pal   = contenu.get("pdf_palette_id")
        if not force and cached_pdf and cached_cover and cached_pal == wanted:
            return jsonify({
                "pdf_url":     cached_pdf,
                "cover_url":   cached_cover,
                "histoire_id": histoire_id,
                "texte_revision": histoire.get("texte_revision") or 0,
                "cached":      True,
            })
        pdf_url, cover_url, used_palette = assembler_pdf_gelato(
            histoire_id, palette_id=wanted, histoire=histoire
        )
        return jsonify({
            "pdf_url":     pdf_url,
            "cover_url":   cover_url,
            "histoire_id": histoire_id,
            "texte_revision": histoire.get("texte_revision") or 0,
            "cached":      False,
        })
    except TitreModifiePendantRendu:
        return jsonify({"error": "Le livre a changé. Relancez le téléchargement."}), 409
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
