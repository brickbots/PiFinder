// INDI driver for the StellarCAT ServoCat, through its PC port.
//
// The ServoCat drives the motors. A digital setting circle (DSC) on its DSC
// port, for example a Nexus DSC or an Argo Navis, gives it the position of the
// telescope. The DSC needs its star alignment before a goto.
//
// The commands are the ones of the ASCOM driver of George Hilios (MPL-2.0),
// https://github.com/ghilios/ASCOM.ghilios.ServoCAT. The ServoCat has no sync
// command and no custom track rates.

#pragma once

#include <chrono>
#include <string>

#include <inditelescope.h>

class ServoCat : public INDI::Telescope
{
    public:
        ServoCat();

        const char *getDefaultName() override;
        bool initProperties() override;
        bool updateProperties() override;
        bool ISNewSwitch(const char *dev, const char *name, ISState *states, char *names[], int n) override;

    protected:
        bool Handshake() override;
        bool ReadScopeStatus() override;
        bool Goto(double ra, double dec) override;
        bool Abort() override;
        bool Park() override;
        bool UnPark() override;
        bool SetTrackEnabled(bool enabled) override;
        bool MoveNS(INDI_DIR_NS dir, TelescopeMotionCommand command) override;
        bool MoveWE(INDI_DIR_WE dir, TelescopeMotionCommand command) override;
        bool saveConfigItems(FILE *fp) override;

    private:
        using Clock = std::chrono::steady_clock;

        struct Status
        {
            double ra;  // hours
            double dec; // degrees
            unsigned char motion;
        };

        // Send a command and read a reply of exactly replySize bytes.
        bool request(const std::string &command, size_t replySize, std::string &reply);
        // Send a command whose reply is the one character that confirms it.
        bool confirm(const std::string &command, char expected);
        bool requestStatus(Status &status);
        bool move(char direction, TelescopeMotionCommand command);
        void updateTrackState(unsigned char motion);

        INDI::PropertySwitch EpochSP {2};
        INDI::PropertyText FirmwareTP {1};

        // The status shows a goto, a park or an unpark a moment after the command.
        Clock::time_point m_CommandTime;
        Clock::time_point m_StatusTime;
        // The arrow directions that move now, 0 for none.
        char m_MovingNS {0};
        char m_MovingWE {0};
        bool m_StatusFault {false};
        bool m_AlignWarned {false};
};
