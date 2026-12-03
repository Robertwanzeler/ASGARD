/* -*-  Mode: C++; c-file-style: "gnu"; indent-tabs-mode:nil; -*- */
/*
 *   Copyright (c) 2020, University of Padova, Dep. of Information Engineering, SIGNET lab
 *
 *   This program is free software; you can redistribute it and/or modify
 *   it under the terms of the GNU General Public License version 2 as
 *   published by the Free Software Foundation;
 *
 *   This program is distributed in the hope that it will be useful,
 *   but WITHOUT ANY WARRANTY; without even the implied warranty of
 *   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 *   GNU General Public License for more details.
 *
 *   You should have received a copy of the GNU General Public License
 *   along with this program; if not, write to the Free Software
 *   Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA  02111-1307  USA
 *
 *   Author: Matteo Pagin <mattpagg@gmail.com>
 */

#include "mmwave-mac-trace.h"

#include <ns3/log.h>
#include <ns3/simulator.h>

#include <cmath>
#include <iomanip>

namespace ns3
{

NS_LOG_COMPONENT_DEFINE("MmWaveMacTrace");

namespace mmwave
{

NS_OBJECT_ENSURE_REGISTERED(MmWaveMacTrace);

std::ofstream MmWaveMacTrace::m_schedAllocTraceFile{};
std::string MmWaveMacTrace::m_schedAllocTraceFilename{};
std::string MmWaveMacTrace::m_schedCellLoadOutputFilename{};
std::map<std::pair<uint16_t, uint8_t>, std::pair<uint64_t, uint64_t>>
    MmWaveMacTrace::m_schedCellLoadCounters{};
std::map<std::pair<uint16_t, uint8_t>, uint64_t> MmWaveMacTrace::m_schedCellLoadWindowStarts{};
std::map<uint16_t, double> MmWaveMacTrace::m_lastCompletedCellLoad{};
bool MmWaveMacTrace::m_schedCellLoadHeaderWritten{false};

MmWaveMacTrace::MmWaveMacTrace()
{
}

MmWaveMacTrace::~MmWaveMacTrace()
{
    if (m_schedAllocTraceFile.is_open())
    {
        m_schedAllocTraceFile.close();
    }
}

TypeId
MmWaveMacTrace::GetTypeId(void)
{
    static TypeId tid = TypeId("ns3::MmWaveMacTrace")
                            .SetParent<Object>()
                            .AddConstructor<MmWaveMacTrace>()
                            .AddAttribute("SchedInfoOutputFilename",
                                          "Name of the file where the allocation info provided by "
                                          "the scheduler will be saved.",
                                          StringValue("EnbSchedAllocTraces.txt"),
                                          MakeStringAccessor(&MmWaveMacTrace::SetOutputFilename),
                                          MakeStringChecker())
                            .AddAttribute("SchedCellLoadOutputFilename",
                                          "Output CSV for per-cell allocated and available "
                                          "scheduler symbols.",
                                          StringValue("EnbSchedCellLoadSummary.csv"),
                                          MakeStringAccessor(
                                              &MmWaveMacTrace::SetSchedCellLoadOutputFilename),
                                          MakeStringChecker());
    return tid;
}

void
MmWaveMacTrace::ReportEnbSchedulingInfo(Ptr<MmWaveMacTrace> enbStats,
                                        MmWaveEnbMac::MmWaveSchedTraceInfo schedParams)
{
    if (m_schedAllocTraceFilename != "/dev/null")
    {
        if (!m_schedAllocTraceFile.is_open())
        {
            m_schedAllocTraceFile.open(m_schedAllocTraceFilename.c_str());
            if (!m_schedAllocTraceFile.is_open())
            {
                NS_FATAL_ERROR("Could not open tracefile");
            }
            m_schedAllocTraceFile
                << "frame\tsubF\tslot\trnti\tfirstSym\tnumSym\ttype\ttddMode\tretxNum\tccId\tcellId"
                << std::endl;
        }
    }

    SlotAllocInfo allocInfo = schedParams.m_indParam.m_slotAllocInfo;
    SfnSf dlSfn =
        schedParams.m_indParam.m_sfnSf; // Holds the intended slot, subframe and frame info
    uint64_t dataSymbols = 0;
    for (const auto& tti : allocInfo.m_ttiAllocInfo)
    {
        if ((tti.m_ttiType == TtiAllocInfo::CTRL_DATA ||
             tti.m_ttiType == TtiAllocInfo::DATA) &&
            tti.m_dci.m_rnti != 0)
        {
            dataSymbols += tti.m_dci.m_numSym;
        }
    }

    const auto cellCarrier = std::make_pair(schedParams.m_cellId, schedParams.m_ccId);
    const uint64_t windowStart =
        static_cast<uint64_t>(std::floor(Simulator::Now().GetSeconds()));
    auto windowIt = m_schedCellLoadWindowStarts.find(cellCarrier);
    if (windowIt == m_schedCellLoadWindowStarts.end())
    {
        m_schedCellLoadWindowStarts[cellCarrier] = windowStart;
    }
    else if (windowStart > windowIt->second)
    {
        const auto& previousCounters = m_schedCellLoadCounters[cellCarrier];
        AppendSchedCellLoadRow(cellCarrier.first,
                               cellCarrier.second,
                               windowIt->second,
                               windowIt->second + 1.0,
                               previousCounters.first,
                               previousCounters.second);
        m_schedCellLoadCounters[cellCarrier] = {0, 0};
        windowIt->second = windowStart;
    }
    auto& counters = m_schedCellLoadCounters[cellCarrier];
    counters.first += dataSymbols;
    counters.second += schedParams.m_symbolsPerSlot;

    if (m_schedAllocTraceFilename == "/dev/null")
    {
        return;
    }

    for (auto iTti : allocInfo.m_ttiAllocInfo)
    {
        // Trace the incoming alloc info
        m_schedAllocTraceFile << +dlSfn.m_frameNum << "\t" << +dlSfn.m_sfNum << "\t"
                              << +dlSfn.m_slotNum << "\t" << +iTti.m_dci.m_rnti << "\t"
                              << +iTti.m_dci.m_symStart << "\t" << +iTti.m_dci.m_numSym << "\t"
                              << iTti.m_ttiType << "\t" << iTti.m_tddMode << "\t"
                              << +iTti.m_dci.m_rv << "\t" << +schedParams.m_ccId << "\t"
                              << schedParams.m_cellId << std::endl;
    }
}

void
MmWaveMacTrace::SetOutputFilename(std::string fileName)
{
    NS_LOG_INFO("Filename: " << fileName);
    m_schedAllocTraceFilename = fileName;
}

void
MmWaveMacTrace::SetSchedCellLoadOutputFilename(std::string fileName)
{
    m_schedCellLoadOutputFilename = fileName;
}

void
MmWaveMacTrace::WriteSchedCellLoadSummary()
{
    EnsureSchedCellLoadHeader();
    const double windowEnd = Simulator::Now().GetSeconds();
    for (const auto& entry : m_schedCellLoadCounters)
    {
        const auto& cellCarrier = entry.first;
        const auto& counters = entry.second;
        const uint64_t windowStart = m_schedCellLoadWindowStarts[cellCarrier];
        if (windowEnd > windowStart && counters.second > 0)
        {
            AppendSchedCellLoadRow(cellCarrier.first,
                                   cellCarrier.second,
                                   windowStart,
                                   windowEnd,
                                   counters.first,
                                   counters.second);
        }
    }
}

void
MmWaveMacTrace::EnsureSchedCellLoadHeader()
{
    if (m_schedCellLoadHeaderWritten)
    {
        return;
    }
    if (m_schedCellLoadOutputFilename.empty())
    {
        NS_FATAL_ERROR("Scheduler cell load output filename is empty");
    }
    std::ofstream output(m_schedCellLoadOutputFilename.c_str(),
                         std::ios_base::out | std::ios_base::trunc);
    if (!output.is_open())
    {
        NS_FATAL_ERROR("Could not open scheduler cell load summary: "
                       << m_schedCellLoadOutputFilename);
    }
    output << "WindowStartSeconds,WindowEndSeconds,CellId,ComponentCarrierId,DataSymbols,"
              "AvailableSymbols"
           << std::endl;
    m_schedCellLoadHeaderWritten = true;
}

void
MmWaveMacTrace::AppendSchedCellLoadRow(uint16_t cellId,
                                       uint8_t componentCarrierId,
                                       uint64_t windowStart,
                                       double windowEnd,
                                       uint64_t dataSymbols,
                                       uint64_t availableSymbols)
{
    if (availableSymbols > 0)
    {
        const double frac = static_cast<double>(dataSymbols) / static_cast<double>(availableSymbols);
        m_lastCompletedCellLoad[cellId] = std::max(0.0, std::min(1.0, frac));
    }
    EnsureSchedCellLoadHeader();
    std::ofstream output(m_schedCellLoadOutputFilename.c_str(), std::ios_base::out | std::ios_base::app);
    if (!output.is_open())
    {
        NS_FATAL_ERROR("Could not append scheduler cell load summary: "
                       << m_schedCellLoadOutputFilename);
    }
    output << windowStart << "," << std::setprecision(12) << windowEnd << "," << cellId << ","
           << +componentCarrierId << "," << dataSymbols << "," << availableSymbols << std::endl;
}

double
MmWaveMacTrace::GetLastCellLoadFraction(uint16_t cellId)
{
    auto it = m_schedCellLoadCounters.find({cellId, 0});
    if (it != m_schedCellLoadCounters.end() && it->second.second >= 1000)
    {
        const double frac =
            static_cast<double>(it->second.first) / static_cast<double>(it->second.second);
        return std::max(0.0, std::min(1.0, frac));
    }
    auto prev = m_lastCompletedCellLoad.find(cellId);
    if (prev != m_lastCompletedCellLoad.end())
    {
        return prev->second;
    }
    return 0.0;
}

} // namespace mmwave

} /* namespace ns3 */
