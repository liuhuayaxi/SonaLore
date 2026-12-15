from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pymupdf
from PIL import Image, ImageDraw

from sonalore_app.vga_filter import classify_page, filter_slides, write_filtered_pdf
from sonalore_app.vga_slides import ExtractionCancelled, Slide


def fixture(kind='slide'):
    image = Image.new('RGB', (512, 384), 'white')
    draw = ImageDraw.Draw(image)
    if kind == 'junk':
        draw.rectangle((0, 0, 511, 383), fill='#2079c9')
        draw.rectangle((0, 362, 511, 383), fill='#303030')
        for y in range(20, 250, 60):
            for x in range(15, 120, 40):
                draw.rectangle((x, y, x + 20, y + 25), fill='yellow')
        return image
    if kind == 'document':
        draw.rectangle((0, 0, 511, 110), fill='#dddddd')
        for y in range(10, 100, 15):
            for x in range(10, 500, 12):
                draw.rectangle((x, y, x + 3, y + 3), fill='#555555')
        draw.rectangle((0, 111, 110, 360), fill='#eeeeee')
        for y in range(125, 340, 50):
            draw.rectangle((10, y, 85, y + 35), fill='white', outline='#aaaaaa')
        draw.rectangle((0, 362, 511, 383), fill='#dddddd')
    for y in range(135, 300, 20):
        for x in range(140, 390, 14):
            draw.rectangle((x, y, x + 5, y + 4), fill='black')
    return image


class VGAFilterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def slides(self, images):
        slides = []
        for index, image in enumerate(images, 1):
            path = self.root / f'{index}.png'
            image.save(path)
            slides.append(Slide(index, index * 3, index * 3 + 2, index * 3 + 2, path))
        return slides

    def test_visual_chrome_and_colored_footer(self):
        for kind in ('slide', 'document', 'junk'):
            image = fixture(kind)
            self.assertEqual(classify_page(image)[0], kind)
            if kind != 'junk':
                ImageDraw.Draw(image).rectangle((0, 350, 511, 383), fill='red')
                self.assertEqual(classify_page(image)[0], kind)
        viewer = fixture()
        draw = ImageDraw.Draw(viewer)
        draw.rectangle((0, 0, 511, 31), fill='#252525')
        draw.rectangle((0, 40, 89, 350), fill='white')
        draw.rectangle((94, 40, 108, 350), fill='#f3f3f3')
        for y in range(45, 340, 50):
            draw.rectangle((10, y, 80, y + 35), outline='#cccccc')
        self.assertEqual(classify_page(viewer)[0], 'junk')
        self.assertEqual(classify_page(Image.new('RGB', (512, 384), '#2079c9'))[0], 'slide')

    def test_full_height_template_strip_is_not_wallpaper_and_taskbar_is_not_a_slide(self):
        slide = fixture()
        draw = ImageDraw.Draw(slide)
        draw.rectangle((0, 0, 31, 383), fill='#006084')
        for y in range(24, 365, 35):
            draw.rectangle((3, y, 15, y + 8), fill='#09b0ec')
        self.assertEqual(classify_page(slide)[0], 'slide')

        desktop = fixture()
        draw = ImageDraw.Draw(desktop)
        draw.rectangle((0, 360, 511, 383), fill='#e3ecf8')
        for x in range(83, 410, 22):
            draw.rectangle((x, 370, x + 3, 381), fill='#084eac')
            draw.rectangle((x + 4, 371, x + 5, 378), fill='#ffca14')
        self.assertEqual(classify_page(desktop)[0], 'junk')
        draw.rectangle((0, 0, 511, 30), fill='#ad492b')
        for x in range(20, 490, 12):
            draw.rectangle((x, 34, x + 3, 54), fill='#353535')
        self.assertEqual(classify_page(desktop)[0], 'document')

    def test_smoothing_sections_and_overlay(self):
        slides = self.slides([fixture('document'), fixture(), fixture(), fixture('document'), fixture('junk')])
        with patch('sonalore_app.vga_filter.comparison_metrics', return_value=(1, 1, 1)):
            result = filter_slides(slides)
        self.assertEqual([p.kind for p in result.pages], ['document'] * 4)
        self.assertEqual(result.decisions[-1]['reason'], 'junk')
        slide = Slide(10, 20, 22, 22, slides[1].image_path)
        with patch('sonalore_app.vga_filter.comparison_metrics', return_value=(1, 1, 1)):
            result = filter_slides([*slides, slide])
        self.assertEqual(result.pages[0].kind, 'slide')
        output = self.root / 'sections.pdf'
        manifest = write_filtered_pdf(result, output)
        repeated = self.root / 'repeated.pdf'
        write_filtered_pdf(result, repeated)
        self.assertEqual(output.read_bytes(), repeated.read_bytes())
        self.assertEqual(manifest['pages'][0]['section'], '课件')
        with pymupdf.open(output) as pdf:
            self.assertEqual([row[1] for row in pdf.get_toc()], ['课件', '作业讲解'])
            self.assertNotIn('作业讲解', pdf[0].get_text())
            self.assertIn('作业讲解', pdf[1].get_text())
            self.assertEqual(len(pdf[1].get_images()), 1)

    def test_identical_pages_with_different_timestamps_have_distinct_asset_content(self):
        slides = self.slides([fixture()])
        output = self.root / 'slides.pdf'
        for enabled in (True, False):
            result = filter_slides(slides, enabled=enabled)
            write_filtered_pdf(result, output)
            first = output.read_bytes()
            write_filtered_pdf(result, output)
            self.assertEqual(output.read_bytes(), first)
            result.pages[0].occurrences[0]['start_sec'] += 1
            write_filtered_pdf(result, output)
            self.assertNotEqual(output.read_bytes(), first)

    def test_near_duplicates_and_subset_keep_earlier_position(self):
        base = fixture()
        near = base.copy()
        ImageDraw.Draw(near).rectangle((480, 330, 482, 332), fill='black')
        complete = base.copy()
        ImageDraw.Draw(complete).rectangle((140, 305, 380, 320), fill='black')
        slides = self.slides([base, near, complete])
        result = filter_slides(slides)
        self.assertEqual(len(result.pages), 1)
        self.assertEqual(result.pages[0].position, 0)
        self.assertEqual(result.pages[0].slide.index, 3)
        self.assertEqual(result.pages[0].slide.start_sec, slides[2].start_sec)
        self.assertEqual(result.pages[0].occurrences, [slide.manifest() for slide in slides])
        self.assertEqual(result.pages[0].slide.captured_sec, slides[2].captured_sec)
        self.assertEqual([d['duplicate_of'] for d in result.decisions[:2]], [3, 3])
        self.assertEqual(filter_slides(self.slides([complete, base])).pages[0].slide.index, 1)

    def test_switches_empty_errors_and_cancel(self):
        slides = self.slides([fixture(), fixture('document'), fixture('junk')])
        result = filter_slides(slides)
        self.assertEqual(len(result.pages), 2)
        self.assertEqual(len(filter_slides(slides, keep_homework=False).pages), 1)
        unfiltered = filter_slides(slides, enabled=False, keep_homework=False)
        self.assertEqual([p.slide.index for p in unfiltered.pages], [1, 2, 3])
        write_filtered_pdf(unfiltered, self.root / 'old.pdf')
        self.assertEqual(filter_slides([]).pages, [])
        with self.assertRaisesRegex(ValueError, '过滤后没有'):
            write_filtered_pdf(filter_slides([]), self.root / 'empty.pdf')
        with self.assertRaises(ExtractionCancelled):
            filter_slides(slides, cancel=lambda: True)
        with self.assertRaises(ExtractionCancelled):
            write_filtered_pdf(result, self.root / 'cancel.pdf', cancel=lambda: True)
        with self.assertRaises(FileNotFoundError):
            filter_slides([Slide(1, 0, 1, 1, self.root / 'missing.png')])
        self.assertFalse((self.root / 'cancel.pdf').exists())

    def test_no_cross_kind_or_shape_deduplication_and_long_runs(self):
        images = [fixture('document'), fixture(), fixture(), fixture(), fixture('document')]
        result = filter_slides(self.slides(images))
        self.assertEqual([d['kind'] for d in result.decisions], ['document', 'slide', 'slide', 'slide', 'document'])
        self.assertEqual([p.kind for p in result.pages], ['slide', 'document'])
        result = filter_slides(self.slides([fixture(), fixture().resize((512, 300))]))
        self.assertEqual(len(result.pages), 2)
