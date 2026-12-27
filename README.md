# ScAdmin3 — School Management System

ScAdmin3 is a web-based school management system for Ghanaian basic schools (Creche to JHS), built with **Django** and **MySQL**. Many schools share one installation. Each school has its own web address and never sees another school's data. Administrators, proprietors, headteachers, coordinators, teachers, bursars, parents and students each get their own dashboard.

---

## ✨ Features

### 🏫 Schools and subscriptions
- Each school has its own address, e.g. `accrahills.yourdomain.com`
- Schools sign up themselves at `/signup/`, starting with a free trial (30 days by default)
- Basic, Standard and Premium plans, priced per term or per year in GH₵
- A platform owner console at `/platform/` for schools, plans and the platform audit log

### 👩‍💼 School administrator
- Runs the school day to day: students, teachers, classes, subjects, enrolments, fee structures, payments, timetables, academic sessions and term dates
- Reports page with key school statistics
- School settings, staff accounts and staff permissions
- Announcements, messages and Ghana Card identity checks for staff

### 🏛️ School leadership
Leaders sign in under **School leadership** and land on a leadership dashboard.
- **School owner / Proprietor**: oversight of the whole school. Approves fee changes, waivers and scholarships, large expenses, salary scales and receipt voids. Reads the audit trail and financial reports. Appoints leaders.
- **Headteacher** (titled Headmaster, Headmistress or Principal): school-wide academic records, reports and promotion. No access to fees, settings or staff accounts.
- **Academic coordinator / Head of department**: academic records for their own sections only.

A teacher can also hold a responsibility, such as Head of Lower Primary, without a separate account. Access comes from permissions, which can be granted or withheld one at a time.

### 💰 Fees and financial controls
- Fee structures, payments and auto-numbered receipts (e.g. `RCP-20261204-A1B2C3`)
- Fee totals for the current academic year, term by term, after approved waivers
- **Receipts are never deleted or re-priced.** A wrong receipt is voided, or corrected by issuing a replacement, with the proprietor's approval.
- Waivers and scholarships, expenses, salary scales (approved amounts only, no payroll yet)
- Debtor aging: what each pupil owes, split into 0–30, 31–60, 61–90 and over 90 days
- Read-only audit trail with old and new values, filters and CSV export
- Approvals inbox for the proprietor. Nobody can approve their own request.

### 🎓 Academic records
- Standard Ghanaian class structure: KG1–2, Basic 1–6, JHS1–3 (Creche and Nursery also supported)
- Student status from applicant to graduated, with a history of every change. Deleting a student archives them and keeps their records.
- A separate enrolment for each academic year, so past classes and results are never overwritten
- Promotion lists with suggested promote / repeat / graduate decisions, and optional approval
- Student history: results by year and term, subject trends, attendance by term, comments, awards and charts, with a CSV transcript

### 👨‍🏫 Teacher
- **Mark attendance** per class or subject (Present / Absent / Late), with corrections recorded
- **Enter grades** per term, with letter grades assigned automatically
- Set assignments and review homework submissions
- "My Students" and the weekly timetable. Timetable checks stop a teacher being double-booked.

### 👨‍👩‍👧 Parent and 🧑‍🎓 Student
- One parent account covers all linked children
- View **grades**, **attendance**, **fees**, **receipts**, **homework** and the **school history**
- Download or print a **report card**

### 🔐 Accounts and security
- Separate sign-in for each role, and two-step sign-in (authenticator app with backup codes)
- Accounts lock after repeated failed sign-ins. An administrator can unlock them.
- Only the proprietor can change the proprietor's own access or two-step sign-in
- Password reset by email, custom 403 and 404 pages
- Secrets and database settings kept in a `.env` file, never committed

---

## 📊 Grading scale

| Score  | Grade |
|--------|-------|
| 90–100 | A+    |
| 80–89  | A     |
| 70–79  | B     |
| 60–69  | C     |
| 50–59  | D     |
| 0–49   | F     |

---

## 🛠️ Tech stack

| Layer      | Technology                                  |
|------------|---------------------------------------------|
| Backend    | Python, Django 5.2                          |
| Database   | MySQL (via PyMySQL)                         |
| Frontend   | Django templates, HTML, CSS, SVG charts     |
| Config     | python-decouple (`.env` file)               |
| Images     | Pillow (profile pictures, Ghana Card photos)|
| 2-step     | pyotp and qrcode                            |

---

## 📁 Project structure

```
ScAdmin3/
├── ScAdmin3/                  # Settings, URLs and templates
│   ├── settings.py
│   ├── urls.py
│   └── templates/             # Dashboards, fees, approvals, audit, leadership, students...
├── core/                      # Main app
│   ├── models.py              # Schools, users, classes, students, grades, fees...
│   ├── tenancy.py             # Keeps each school's data separate
│   ├── permissions.py         # Roles and permissions
│   ├── structure.py           # Class structure (KG, Basic, JHS)
│   ├── finance.py             # Fee totals, waivers and debtor aging
│   ├── approvals.py           # Proprietor approval requests
│   ├── views.py, academic_views.py, finance_views.py, platform_views.py ...
│   ├── test_*.py, tests.py    # Tests
│   └── management/commands/
│       ├── seed.py            # Demo data
│       ├── check_tenancy.py   # Checks no record crosses between schools
│       └── history_gaps.py    # Lists results with no academic year
├── docs/
│   ├── academic-records.md    # Class structure, roles, lifecycle, student history
│   └── financial-controls.md  # Receipts, approvals, audit trail, debtors
├── static/                    # CSS and images
├── .env.example               # Template for your environment variables
├── requirements.txt
└── manage.py
```

---

## 🚀 Getting started

### Prerequisites
- Python 3.10+
- MySQL server
- Git

### 1. Clone the repository
```bash
git clone https://github.com/Cash-Eze2/ScAdmin3.git
cd ScAdmin3
```

### 2. Create and activate a virtual environment
```bash
python -m venv venv

# Windows
venv\Scripts\activate

# macOS / Linux
source venv/bin/activate
```

### 3. Install dependencies
```bash
pip install -r requirements.txt
```

### 4. Create the MySQL database
```sql
CREATE DATABASE scadmin CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'scadmin_user'@'localhost' IDENTIFIED BY 'your-mysql-password';
GRANT ALL PRIVILEGES ON scadmin.* TO 'scadmin_user'@'localhost';
GRANT ALL PRIVILEGES ON test_scadmin.* TO 'scadmin_user'@'localhost';  -- for running tests
FLUSH PRIVILEGES;
```

### 5. Set up your environment variables
Copy the example file and fill in your own values:
```bash
cp .env.example .env
```

```env
SECRET_KEY=paste-a-new-secret-key-here
DEBUG=True
ALLOWED_HOSTS=127.0.0.1,localhost,.localhost
DB_NAME=scadmin
DB_USER=scadmin_user
DB_PASSWORD=your-mysql-password
DB_HOST=127.0.0.1
DB_PORT=3306
```

`.env.example` also has settings for email, Ghana Card checks (`IDV_PROVIDER=test` for development), the Django admin address and the landing-page contact email.

Generate a fresh secret key with:
```bash
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

> ⚠️ Never commit your `.env` file. Before going live, change `ADMIN_URL` to a random path.

### 6. Run migrations
```bash
python manage.py migrate
```

> Upgrading an existing database? Back it up first: `mysqldump -u scadmin_user -p scadmin > backup.sql`

### 7. Load the demo data (optional)
```bash
python manage.py seed
```
This creates two demo schools with the same usernames, to show that schools never see each other:

| School              | Address                              | Plan              |
|---------------------|--------------------------------------|-------------------|
| Accra Hills Academy | http://accrahills.localhost:8000/    | Premium, paid     |
| Kumasi Ridge School | http://kumasiridge.localhost:8000/   | Basic, on trial   |

Every demo account's password is **`demo12345`**.

| Role                        | Username       | Sign in under      |
|-----------------------------|----------------|--------------------|
| School administrator        | `demo_admin`   | School Administrator |
| School owner / Proprietor   | `proprietor`   | School leadership  |
| Headteacher (Headmistress)  | `headmistress` | School leadership  |
| Academic coordinator (JHS)  | `coordinator`  | School leadership  |
| Accountant / Bursar         | `bursar`       | Accountant         |
| Teacher                     | `teacher1`     | Teacher            |
| Teacher (KG 2B)             | `teacher5`     | Teacher            |
| Parent                      | `parent1`      | Parent             |
| Student                     | `student1`     | Student            |
| Platform owner              | `owner`        | http://localhost:8000/platform/sign-in/ |

Use demo data for local testing only.

### 8. Start the server
```bash
python manage.py runserver
```
Open a school's address, e.g. **http://accrahills.localhost:8000/**, and sign in. `*.localhost` works in Chrome, Edge and Firefox without any extra setup.

---

## 🧭 Main pages

Open these at a school's address.

| URL                     | Who                        | Purpose                              |
|-------------------------|----------------------------|--------------------------------------|
| `/`                     | Everyone                   | Sign in                              |
| `/admin-dashboard/`     | Administrator              | Administrator overview               |
| `/leadership/`          | Proprietor, head, coordinator | Leadership overview               |
| `/manage/<kind>/`       | Administrator              | Manage records                       |
| `/reports/`             | Administrator, leadership  | School reports                       |
| `/students/`            | Staff                      | Student directory and history        |
| `/promotion/`           | Administrator, head        | Promotion lists                      |
| `/staff/permissions/`   | Administrator, proprietor  | Staff permissions                    |
| `/fees/`                | Administrator, proprietor, bursar | Fees overview                 |
| `/approvals/`           | Proprietor                 | Approvals inbox                      |
| `/audit/`               | Administrator, proprietor  | Audit trail                          |
| `/fees/debtors/`        | Administrator, proprietor, bursar | Debtor aging                  |
| `/teacher-dashboard/`   | Teacher                    | Teacher overview                     |
| `/attendance/`          | Teacher                    | Attendance                           |
| `/subjects/`            | Teacher                    | Subjects, attendance and grades      |
| `/timetable/`           | All                        | Weekly timetable                     |
| `/student-dashboard/`   | Student                    | Student overview                     |
| `/parent-dashboard/`    | Parent                     | Parent overview                      |
| `/my-fees/`             | Student, parent            | Fees and receipts                    |
| `/report-card/`         | Student, parent            | Report card                          |
| `/history/`             | Student, parent            | School history                       |
| `/profile/`             | All                        | Profile and password change          |
| `/security/`            | All                        | Two-step sign-in and security        |

On the main address (`http://localhost:8000/`): `/signup/` registers a new school, `/find-school/` finds a school's address, and `/platform/` is the platform owner console.

More detail is in [`docs/academic-records.md`](docs/academic-records.md) and [`docs/financial-controls.md`](docs/financial-controls.md).

---

## 🧪 Running tests
```bash
python manage.py test core
```
Django creates a separate `test_scadmin` database, runs the tests there and deletes it, so your real data isn't touched. Your MySQL user needs access to `test_scadmin` (see step 4).

Two checks to run after migrating a copy of real data:
```bash
python manage.py check_tenancy   # no record crosses between schools
python manage.py history_gaps    # results with no academic year
```
Neither changes anything.

---

## 🗺️ Roadmap
- [x] Parent/guardian portal
- [x] Proprietor approvals and audit trail
- [ ] Online fee payments (e.g. Mobile Money)
- [ ] SMS and email notifications to parents
- [ ] Payroll and payslips
- [ ] BECE grading, report-card approval and release
- [ ] Lesson notes and duty roster
- [ ] Export reports to PDF/Excel

---

## 🤝 Contributing
1. Fork the repo
2. Create a branch: `git checkout -b feature/my-feature`
3. Commit your changes: `git commit -m "Add my feature"`
4. Push: `git push origin feature/my-feature`
5. Open a pull request

---

## 👤 Author
**Cash-Eze2** — [GitHub](https://github.com/Cash-Eze2)

---

## 📄 License
This project is for educational use. Add a license (e.g. MIT) if you plan to share it publicly.
