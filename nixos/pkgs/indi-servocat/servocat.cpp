#include "servocat.h"

#include <cctype>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <poll.h>
#include <unistd.h>

#include <connectionplugins/connectionserial.h>
#include <connectionplugins/connectiontcp.h>
#include <indicom.h>
#include <libastro.h>
#include <libnova/julian_day.h>

namespace
{
// Firmware 6.1. An older version does not reply to the version command.
constexpr int MIN_VERSION = 61;
// A ServoCat without an aligned DSC takes more than 2 s for a status.
constexpr int REPLY_TIMEOUT_S = 4;
constexpr std::chrono::seconds NO_DSC_REPLY_TIME {2};
constexpr std::chrono::seconds STATUS_DELAY {2};
constexpr int STATUS_ATTEMPTS = 2;
// The ServoCat manual permits two position requests per second.
constexpr std::chrono::milliseconds STATUS_PERIOD {500};

// The bits of the motion byte in the status.
constexpr unsigned char MOTION_TRACK = 1;
constexpr unsigned char MOTION_USER  = 2;
constexpr unsigned char MOTION_GOTO  = 4;
constexpr unsigned char MOTION_PARK  = 8;
constexpr unsigned char MOTION_ALIGN = 16;

constexpr size_t STATUS_SIZE = 20;
// A goto to these coordinates stops the current goto.
const std::string STOP_GOTO = "G99.99999 +99.9999";

enum { EPOCH_J2000, EPOCH_JNOW };

std::unique_ptr<ServoCat> servocat(new ServoCat());

// The XOR of all characters after the first one.
char checksum(const std::string &text)
{
    char result = 0;
    for (size_t i = 1; i < text.size(); i++)
        result ^= text[i];
    return result;
}

std::string withChecksum(const std::string &command)
{
    return command + checksum(command);
}

// True when text has the form of pattern: '0' is a digit, '+' is a sign, and
// each other character is itself.
bool matches(const std::string &text, const std::string &pattern)
{
    if (text.size() < pattern.size())
        return false;
    for (size_t i = 0; i < pattern.size(); i++)
    {
        const char c = text[i];
        const bool good = pattern[i] == '0' ? std::isdigit(static_cast<unsigned char>(c)) != 0
                          : pattern[i] == '+' ? c == '+' || c == '-'
                          : c == pattern[i];
        if (!good)
            return false;
    }
    return true;
}

std::string hex(const std::string &bytes)
{
    std::string text;
    char part[4];
    for (const unsigned char c : bytes)
    {
        snprintf(part, sizeof(part), "%02X ", c);
        text += part;
    }
    return text;
}

// Discard the data of an earlier reply that came too late.
void discardInput(int fd)
{
    char buffer[64];
    pollfd input {fd, POLLIN, 0};
    while (poll(&input, 1, 0) > 0 && (input.revents & POLLIN) && read(fd, buffer, sizeof(buffer)) > 0)
        ;
}
}

ServoCat::ServoCat()
{
    setVersion(0, 1);
    SetTelescopeCapability(TELESCOPE_CAN_GOTO | TELESCOPE_CAN_PARK | TELESCOPE_CAN_ABORT | TELESCOPE_HAS_TIME |
                           TELESCOPE_HAS_LOCATION | TELESCOPE_CAN_CONTROL_TRACK | TELESCOPE_CAN_SET_MOUNT_TYPE,
                           4);
    setTelescopeConnection(CONNECTION_SERIAL | CONNECTION_TCP);
}

const char *ServoCat::getDefaultName()
{
    return "ServoCat";
}

bool ServoCat::initProperties()
{
    INDI::Telescope::initProperties();
    SetParkDataType(PARK_NONE);
    setMountType(MOUNT_ALTAZ);

    serialConnection->setDefaultBaudRate(Connection::Serial::B_9600);
    // A Nexus DSC with its WiFi protocol at ServoCat.
    tcpConnection->setDefaultHost("10.0.0.1");
    tcpConnection->setDefaultPort(4060);

    // The epoch of the coordinates on the PC port, which is the one of the DSC.
    EpochSP[EPOCH_J2000].fill("J2000", "J2000", ISS_ON);
    EpochSP[EPOCH_JNOW].fill("JNOW", "JNow", ISS_OFF);
    EpochSP.fill(getDeviceName(), "SERVOCAT_EPOCH", "DSC epoch", OPTIONS_TAB, IP_RW, ISR_1OFMANY, 60, IPS_IDLE);
    EpochSP.load();

    FirmwareTP[0].fill("VERSION", "Version", "");
    FirmwareTP.fill(getDeviceName(), "SERVOCAT_FIRMWARE", "Firmware", INFO_TAB, IP_RO, 60, IPS_IDLE);

    addAuxControls();
    return true;
}

bool ServoCat::updateProperties()
{
    INDI::Telescope::updateProperties();
    if (isConnected())
    {
        defineProperty(EpochSP);
        defineProperty(FirmwareTP);
    }
    else
    {
        deleteProperty(EpochSP);
        deleteProperty(FirmwareTP);
    }
    return true;
}

bool ServoCat::ISNewSwitch(const char *dev, const char *name, ISState *states, char *names[], int n)
{
    if (dev != nullptr && strcmp(dev, getDeviceName()) == 0 && EpochSP.isNameMatch(name))
    {
        EpochSP.update(states, names, n);
        EpochSP.setState(IPS_OK);
        EpochSP.apply();
        saveConfig(EpochSP);
        return true;
    }
    return INDI::Telescope::ISNewSwitch(dev, name, states, names, n);
}

bool ServoCat::saveConfigItems(FILE *fp)
{
    INDI::Telescope::saveConfigItems(fp);
    EpochSP.save(fp);
    return true;
}

bool ServoCat::request(const std::string &command, size_t replySize, std::string &reply)
{
    char error[MAXRBUF];
    int count = 0;
    reply.assign(replySize, '\0');

    discardInput(PortFD);
    LOGF_DEBUG("CMD <%s>", hex(command).c_str());
    int rc = tty_write(PortFD, command.data(), command.size(), &count);
    if (rc == TTY_OK)
        rc = tty_read(PortFD, &reply[0], replySize, REPLY_TIMEOUT_S, &count);
    if (rc != TTY_OK)
    {
        tty_error_msg(rc, error, sizeof(error));
        LOGF_DEBUG("No complete reply: %s", error);
        return false;
    }
    LOGF_DEBUG("RES <%s>", hex(reply).c_str());
    return true;
}

bool ServoCat::confirm(const std::string &command, char expected)
{
    std::string reply;
    if (!request(command, 1, reply))
    {
        LOGF_ERROR("The ServoCat did not reply to the command %c.", command[0]);
        return false;
    }
    if (reply[0] != expected)
    {
        LOGF_ERROR("The ServoCat refused the command %c.", command[0]);
        return false;
    }
    return true;
}

bool ServoCat::Handshake()
{
    // The version, for example "70.A" and a zero byte.
    std::string reply;
    if (!request("v", 5, reply) || !matches(reply, "00.") || reply[4] != '\0')
    {
        LOG_ERROR("No ServoCat found. The driver needs firmware 6.1 or later.");
        return false;
    }
    const std::string version = reply.substr(0, 4);
    if (std::atoi(version.c_str()) < MIN_VERSION)
    {
        LOGF_ERROR("The driver needs firmware 6.1 or later. This ServoCat has %s.", version.c_str());
        return false;
    }
    LOGF_INFO("ServoCat firmware %s.", version.c_str());
    FirmwareTP[0].setText(version);
    FirmwareTP.setState(IPS_OK);

    m_CommandTime = m_StatusTime = {};
    m_MovingNS = m_MovingWE = 0;
    m_StatusFault = m_AlignWarned = false;
    return true;
}

bool ServoCat::requestStatus(Status &status)
{
    // " 05.12345 +20.1234", the motion byte and the checksum.
    std::string reply;
    for (int attempt = 0; attempt < STATUS_ATTEMPTS; attempt++)
    {
        const auto start = Clock::now();
        if (!request("\x0E", STATUS_SIZE, reply))
            return false;
        const auto elapsed = Clock::now() - start;
        if (!matches(reply, " 00.00000 +00.0000") ||
                checksum(reply.substr(0, STATUS_SIZE - 1)) != reply[STATUS_SIZE - 1])
        {
            LOGF_DEBUG("Bad status: %s", hex(reply).c_str());
            continue;
        }
        status.ra     = std::strtod(reply.substr(1, 8).c_str(), nullptr);
        status.dec    = std::strtod(reply.substr(10, 8).c_str(), nullptr);
        status.motion = reply[18];
        // The ServoCat sends zeros when the DSC does not answer it.
        return status.ra != 0 || status.dec != 0 || status.motion != 0 || elapsed < NO_DSC_REPLY_TIME;
    }
    return false;
}

bool ServoCat::ReadScopeStatus()
{
    // PiFinder can set a shorter polling period than the ServoCat permits.
    if (Clock::now() - m_StatusTime < STATUS_PERIOD)
        return !m_StatusFault;
    m_StatusTime = Clock::now();

    Status status;
    if (!requestStatus(status))
    {
        if (!m_StatusFault)
            LOG_ERROR("No position from the ServoCat. Check that the DSC is on, connected and aligned.");
        m_StatusFault = true;
        return false;
    }
    if (m_StatusFault)
        LOG_INFO("The ServoCat sends its position again.");
    m_StatusFault = false;

    if (!(status.motion & MOTION_ALIGN) && !m_AlignWarned)
    {
        LOG_WARN("The ServoCat reports no star alignment. Align the DSC before a goto.");
        m_AlignWarned = true;
    }

    updateTrackState(status.motion);

    INDI::IEquatorialCoordinates position {status.ra, status.dec};
    if (EpochSP[EPOCH_J2000].getState() == ISS_ON)
    {
        INDI::IEquatorialCoordinates j2000 = position;
        INDI::J2000toObserved(&j2000, ln_get_julian_from_sys(), &position);
    }
    NewRaDec(position.rightascension, position.declination);
    return true;
}

void ServoCat::updateTrackState(unsigned char motion)
{
    if (motion & (MOTION_GOTO | MOTION_USER))
    {
        if (TrackState != SCOPE_PARKING)
            TrackState = SCOPE_SLEWING;
        return;
    }
    if (Clock::now() - m_CommandTime < STATUS_DELAY)
        return;
    if (motion & MOTION_PARK)
    {
        if (TrackState != SCOPE_PARKED)
            SetParked(true);
        return;
    }
    if (TrackState == SCOPE_PARKING)
        return;
    if (isParked())
        SetParked(false);
    TrackState = motion & MOTION_TRACK ? SCOPE_TRACKING : SCOPE_IDLE;
}

bool ServoCat::Goto(double ra, double dec)
{
    INDI::IEquatorialCoordinates target {ra, dec};
    if (EpochSP[EPOCH_J2000].getState() == ISS_ON)
    {
        INDI::IEquatorialCoordinates observed = target;
        INDI::ObservedToJ2000(&observed, ln_get_julian_from_sys(), &target);
    }
    // Round first: 23.999999 h is 00.00000 h, and not 24.00000 h.
    const double hours = std::fmod(std::round(range24(target.rightascension) * 1e5) / 1e5, 24.0);
    char command[32];
    snprintf(command, sizeof(command), "G%08.5f %+08.4f", hours, target.declination);
    if (!confirm(withChecksum(command), 'G'))
        return false;
    m_CommandTime = Clock::now();
    TrackState    = SCOPE_SLEWING;
    return true;
}

bool ServoCat::Abort()
{
    // Send each stop, also when one of them fails.
    bool stopped = confirm(withChecksum(STOP_GOTO), 'X');
    if (m_MovingNS)
        stopped = move(m_MovingNS, MOTION_STOP) && stopped;
    if (m_MovingWE)
        stopped = move(m_MovingWE, MOTION_STOP) && stopped;
    m_CommandTime = {};
    return stopped;
}

bool ServoCat::Park()
{
    if (!confirm("P", 'P'))
        return false;
    m_CommandTime = Clock::now();
    TrackState    = SCOPE_PARKING;
    return true;
}

bool ServoCat::UnPark()
{
    if (!confirm("p", 'p'))
        return false;
    m_CommandTime = Clock::now();
    SetParked(false);
    return true;
}

bool ServoCat::SetTrackEnabled(bool enabled)
{
    return enabled ? confirm("RI", 'I') : confirm("RF", 'F');
}

bool ServoCat::move(char direction, TelescopeMotionCommand command)
{
    // Rate 0 stops the axis. Rates 1 to 4 are guide slow, guide fast, jog and slew.
    const int rate = command == MOTION_START ? SlewRateSP.findOnSwitchIndex() + 1 : 0;
    const std::string text = {'M', direction, static_cast<char>('0' + rate)};
    if (!confirm(withChecksum(text), 'M'))
        return false;
    char &moving = direction == 'N' || direction == 'S' ? m_MovingNS : m_MovingWE;
    moving       = command == MOTION_START ? direction : 0;
    return true;
}

bool ServoCat::MoveNS(INDI_DIR_NS dir, TelescopeMotionCommand command)
{
    return move(dir == DIRECTION_NORTH ? 'N' : 'S', command);
}

bool ServoCat::MoveWE(INDI_DIR_WE dir, TelescopeMotionCommand command)
{
    return move(dir == DIRECTION_WEST ? 'W' : 'E', command);
}
