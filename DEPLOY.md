# คู่มือ Deploy (สำหรับผู้ดูแลระบบ)

โปรเจค Django 5.1 (Python 3.11) โดเมน: learnnify.net

## Environment variables ที่ต้องตั้ง
| Key | ค่า |
|---|---|
| SECRET_KEY | สตริงสุ่มยาว |
| DEBUG | False |
| DATABASE_URL | Postgres connection string (ถ้าไม่ตั้ง จะใช้ sqlite) |
| ALLOWED_HOSTS | learnnify.net,www.learnnify.net |
| CSRF_TRUSTED_ORIGINS | https://learnnify.net,https://www.learnnify.net |
| DJANGO_TEACHER_USERNAME / DJANGO_TEACHER_PASSWORD | บัญชีครูเริ่มต้น |
| GEMINI_API_KEY | (ไม่บังคับ) ฟีเจอร์ AI |

## คำสั่ง
- Build: `./build.sh` (pip install, collectstatic, migrate, ensure_demo_users)
- Start: `gunicorn oopelearn.wsgi`

## หลัง deploy
1. ล็อกอินเป็นครู สร้างวิชา "หน่วยที่ 1" ถึง "หน่วยที่ 6"
2. `python manage.py import_student_roster` (นำเข้ารายชื่อนักเรียน)
3. `python manage.py sync_course_content` (ถ้ามีไฟล์ใน course_content/unit_N)

## กันเว็บหลับบน Render แพ็กเกจฟรี
- แอป ping `/healthz/` ของตัวเองทุก 5 นาที (`oopelearn/keepalive.py`) ทำงานเฉพาะบน Render และปิดได้ด้วย `KEEP_ALIVE=0`
- ถ้าเซิร์ฟเวอร์หยุดไปแล้ว การ ping ตัวเองปลุกกลับมาไม่ได้ แนะนำให้ตั้งตัวตรวจสอบภายนอก (เช่น UptimeRobot) เรียก `/healthz/` ทุก 5 นาทีเป็นตัวสำรอง
- ถ้าต้องการรับประกันว่าไม่หลับ ให้ใช้แพ็กเกจแบบเสียเงินของ Render
- แพ็กเกจฟรีมีชั่วโมงใช้งานรายเดือนจำกัดต่อบัญชี การเปิดตลอดเวลาใช้ได้พอสำหรับบริการเดียว

## หมายเหตุ
- ไฟล์ที่อัปโหลดอยู่ใน `media/` ต้องเก็บถาวร (disk หรือที่เก็บไฟล์ภายนอก) ไม่เช่นนั้นจะหายเมื่อ deploy ใหม่
- ห้ามใช้รหัสผ่านทดสอบใน Readme.md บนเว็บจริง
