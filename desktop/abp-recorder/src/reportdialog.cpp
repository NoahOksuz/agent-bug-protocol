#include "reportdialog.h"
#include "sender.h"

#include <QBuffer>
#include <QCloseEvent>
#include <QDialogButtonBox>
#include <QFormLayout>
#include <QHBoxLayout>
#include <QImageReader>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QPushButton>
#include <QSlider>
#include <QThread>
#include <QVBoxLayout>

namespace {
QImage decode(const QByteArray &jpeg, QSize fit = {})
{
    QBuffer b(const_cast<QByteArray *>(&jpeg));
    b.open(QIODevice::ReadOnly);
    QImageReader r(&b, "JPEG");
    if (fit.isValid()) r.setScaledSize(r.size().scaled(fit, Qt::KeepAspectRatio)); // fast DCT-domain downscale
    return r.read();
}

QString fmtDuration(qint64 secs)
{
    return secs >= 60 ? QStringLiteral("%1m %2s").arg(secs / 60).arg(secs % 60) : QStringLiteral("%1s").arg(secs);
}
}

ReportDialog::ReportDialog(FrameList snapshot, int fps, QWidget *parent)
    : QDialog(parent), m_frames(std::move(snapshot)), m_fps(fps)
{
    setWindowTitle(tr("Report bug - Agent Bug Protocol"));
    setWindowIcon(QIcon::fromTheme(QStringLiteral("tools-report-bug")));
    resize(980, 760);
    const int n = m_frames.size();

    auto *intro = new QLabel(tr("<b>Your last %1 of screen, already captured in memory.</b> "
                                "Trim it to the part that shows the bug. Nothing leaves this computer until you press Send.")
                                 .arg(fmtDuration(n / m_fps)));
    intro->setWordWrap(true);

    m_preview = new QLabel;
    m_preview->setAlignment(Qt::AlignCenter);
    m_preview->setMinimumSize(640, 360);
    m_preview->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Expanding);
    m_preview->setStyleSheet(QStringLiteral("background:#111; border-radius:6px;"));
    m_position = new QLabel;

    auto mkSlider = [n](int value) {
        auto *s = new QSlider(Qt::Horizontal);
        s->setRange(0, qMax(0, n - 1));
        s->setValue(value);
        return s;
    };
    m_scrub = mkSlider(n - 1);
    m_start = mkSlider(0);
    m_end = mkSlider(n - 1);

    // Filmstrip: one thumbnail per second, click to jump there.
    m_strip = new QListWidget;
    m_strip->setViewMode(QListView::IconMode);
    m_strip->setFlow(QListView::LeftToRight);
    m_strip->setWrapping(false);
    m_strip->setMovement(QListView::Static);
    m_strip->setIconSize(QSize(144, 81));
    m_strip->setFixedHeight(130);
    m_strip->setHorizontalScrollMode(QAbstractItemView::ScrollPerPixel);
    for (int i = 0; i < n; i += m_fps) {
        const qint64 ago = (n - 1 - i) / m_fps;
        auto *item = new QListWidgetItem(QIcon(QPixmap::fromImage(decode(m_frames[i].jpeg, QSize(144, 81)))),
                                         QStringLiteral("-%1:%2").arg(ago / 60).arg(ago % 60, 2, 10, QChar(u'0')));
        item->setData(Qt::UserRole, i);
        m_strip->addItem(item);
    }
    if (m_strip->count()) m_strip->scrollToItem(m_strip->item(m_strip->count() - 1));

    auto *setStart = new QPushButton(tr("Start here"));
    auto *setEnd = new QPushButton(tr("End here"));
    auto *trimForm = new QFormLayout;
    auto *startRow = new QHBoxLayout; startRow->addWidget(m_start); startRow->addWidget(setStart);
    auto *endRow = new QHBoxLayout; endRow->addWidget(m_end); endRow->addWidget(setEnd);
    trimForm->addRow(tr("Trim start"), startRow);
    trimForm->addRow(tr("Trim end"), endRow);

    m_complaint = new QLineEdit;
    m_complaint->setPlaceholderText(tr("What went wrong? e.g. \"Coupon code is accepted but the total doesn't change\""));
    m_complaint->setClearButtonEnabled(true);

    m_summary = new QLabel;
    m_summary->setWordWrap(true);
    m_summary->setStyleSheet(QStringLiteral("padding:8px; border:1px solid palette(mid); border-radius:6px;"));
    m_status = new QLabel;

    m_send = new QPushButton(QIcon::fromTheme(QStringLiteral("document-send")), tr("Send"));
    m_discard = new QPushButton(QIcon::fromTheme(QStringLiteral("edit-delete")), tr("Discard"));
    m_send->setDefault(true);
    auto *buttons = new QHBoxLayout;
    buttons->addWidget(m_status, 1);
    buttons->addWidget(m_discard);
    buttons->addWidget(m_send);

    auto *lay = new QVBoxLayout(this);
    lay->addWidget(intro);
    lay->addWidget(m_preview, 1);
    auto *scrubRow = new QHBoxLayout; scrubRow->addWidget(m_scrub, 1); scrubRow->addWidget(m_position);
    lay->addLayout(scrubRow);
    lay->addWidget(m_strip);
    lay->addLayout(trimForm);
    lay->addWidget(new QLabel(tr("What went wrong?")));
    lay->addWidget(m_complaint);
    lay->addWidget(m_summary);
    lay->addLayout(buttons);

    connect(m_scrub, &QSlider::valueChanged, this, &ReportDialog::showFrame);
    connect(m_strip, &QListWidget::itemClicked, this, [this](QListWidgetItem *it) { m_scrub->setValue(it->data(Qt::UserRole).toInt()); });
    connect(m_start, &QSlider::valueChanged, this, [this](int v) {
        if (v > m_end->value()) m_end->setValue(v);
        m_scrub->setValue(v);
        updateTrim();
    });
    connect(m_end, &QSlider::valueChanged, this, [this](int v) {
        if (v < m_start->value()) m_start->setValue(v);
        m_scrub->setValue(v);
        updateTrim();
    });
    connect(setStart, &QPushButton::clicked, this, [this] { m_start->setValue(m_scrub->value()); });
    connect(setEnd, &QPushButton::clicked, this, [this] { m_end->setValue(m_scrub->value()); });
    connect(m_complaint, &QLineEdit::textChanged, this, &ReportDialog::updateTrim);
    connect(m_discard, &QPushButton::clicked, this, &QDialog::reject);
    connect(m_send, &QPushButton::clicked, this, &ReportDialog::send);

    showFrame(m_scrub->value());
    updateTrim();
    m_complaint->setFocus();
}

ReportDialog::~ReportDialog()
{
    m_frames.clear(); // drop our reference to the snapshot immediately
}

void ReportDialog::reject()
{
    if (!m_discard->isEnabled()) return; // a send is in flight
    QDialog::reject();
}

void ReportDialog::resizeEvent(QResizeEvent *e)
{
    QDialog::resizeEvent(e);
    showFrame(m_scrub->value()); // re-fit the preview
}

void ReportDialog::showFrame(int i)
{
    if (i < 0 || i >= m_frames.size()) {
        m_preview->setText(tr("No frames buffered yet."));
        return;
    }
    QImage img = decode(m_frames[i].jpeg, m_preview->contentsRect().size() - QSize(4, 4));
    const bool inRange = i >= m_start->value() && i <= m_end->value();
    if (!inRange) { // show trimmed-away frames dimmed
        QImage g = img.convertToFormat(QImage::Format_Grayscale8);
        img = g.convertToFormat(QImage::Format_RGB32);
    }
    m_preview->setPixmap(QPixmap::fromImage(img));
    const qint64 ago = (m_frames.size() - 1 - i) / m_fps;
    m_position->setText(tr("%1s ago%2").arg(ago).arg(inRange ? QString() : tr(" (trimmed)")));
}

FrameList ReportDialog::trimmed() const
{
    if (m_frames.isEmpty()) return {};
    return m_frames.mid(m_start->value(), m_end->value() - m_start->value() + 1);
}

void ReportDialog::updateTrim()
{
    const FrameList t = trimmed();
    qint64 bytes = 0;
    for (const auto &f : t) bytes += f.jpeg.size();
    for (int r = 0; r < m_strip->count(); ++r) {
        auto *it = m_strip->item(r);
        const int i = it->data(Qt::UserRole).toInt();
        const bool in = i >= m_start->value() && i <= m_end->value();
        it->setFlags(in ? (Qt::ItemIsEnabled | Qt::ItemIsSelectable) : Qt::NoItemFlags);
    }
    const QString complaint = m_complaint->text().trimmed();
    m_summary->setText(tr("<b>This is exactly what will be sent:</b> %1 frames, %2 of video (H.264, encoded from ~%3 MB of frames), "
                          "plus your sentence above, to <tt>%4</tt>. Nothing else - no audio, no files, no other screens.")
                           .arg(t.size())
                           .arg(fmtDuration(qRound(double(t.size()) / m_fps)))
                           .arg(QString::number(bytes / 1e6, 'f', 1))
                           .arg(serverUrl().toString().toHtmlEscaped()));
    m_send->setEnabled(!t.isEmpty() && !complaint.isEmpty());
    showFrame(m_scrub->value());
}

void ReportDialog::send()
{
    const QString complaint = m_complaint->text().trimmed();
    const FrameList frames = trimmed();
    if (frames.isEmpty() || complaint.isEmpty()) return;

    for (auto *w : std::initializer_list<QWidget *>{m_send, m_discard, m_start, m_end, m_complaint}) w->setEnabled(false);
    m_status->setText(tr("Encoding %1 frames...").arg(frames.size()));

    auto result = std::make_shared<std::pair<QByteArray, QString>>();
    QThread *worker = QThread::create([frames, fps = m_fps, result] { result->first = encodeMp4(frames, fps, &result->second); });
    connect(worker, &QThread::finished, worker, &QObject::deleteLater);
    connect(worker, &QThread::finished, this, [this, result, complaint] {
        auto fail = [this](const QString &e) {
            m_status->setText(QStringLiteral("<span style='color:#c0392b'>%1</span>").arg(e.toHtmlEscaped()));
            for (auto *w : std::initializer_list<QWidget *>{m_send, m_discard, m_start, m_end, m_complaint}) w->setEnabled(true);
        };
        if (result->first.isEmpty()) return fail(tr("Encoding failed: %1").arg(result->second));
        m_status->setText(tr("Uploading %1 MB...").arg(QString::number(result->first.size() / 1e6, 'f', 1)));
        uploadReport(result->first, complaint, this, [this, fail](const QString &jobId, const QString &err) {
            if (jobId.isEmpty()) return fail(tr("Upload failed: %1").arg(err));
            Q_EMIT reported(jobId);
            accept();
        });
        result->first.clear();
    });
    worker->start();
}
