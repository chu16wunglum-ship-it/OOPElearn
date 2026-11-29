from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from accounts.score_import import ScoreImportError, import_scores


class Command(BaseCommand):
    help = (
        'Imports the gradebook .xlsx: sheet 1 = pre-test (/30) + in-course units 1-6 (/10), '
        'sheet 2 = post-test (/30). Rows are matched to students std01..stdNN by the "คนที่" number '
        'and the name must match. Scores are stored directly. Safe to re-run.'
    )

    def add_arguments(self, parser):
        parser.add_argument('xlsx')
        parser.add_argument('--username-prefix', default='std')

    def handle(self, *args, **options):
        path = Path(options['xlsx'])
        if not path.is_file():
            raise CommandError(f'ไม่พบไฟล์ {path}')
        try:
            result = import_scores(path, options['username_prefix'])
        except ScoreImportError as exc:
            raise CommandError(str(exc))
        for line in result['skipped']:
            self.stdout.write(self.style.WARNING(f'ข้าม {line}'))
        self.stdout.write(self.style.SUCCESS(f'นำเข้าคะแนน {result["updated"]} คน, ข้าม {len(result["skipped"])} คน'))
